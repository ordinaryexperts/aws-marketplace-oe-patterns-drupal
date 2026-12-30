import json
import os
import subprocess

import aws_cdk as core
import aws_cdk.assertions as assertions

from drupal.drupal_stack import DrupalStack


def synth():
    app = core.App()
    stack = DrupalStack(app, "drupal")
    return assertions.Template.from_stack(stack)


def _launch_template_user_data(t):
    lts = t.find_resources("AWS::EC2::LaunchTemplate")
    assert len(lts) == 1
    user_data = next(iter(lts.values()))["Properties"]["LaunchTemplateData"]["UserData"]
    return json.dumps(user_data)


def _instance_role(t):
    roles = [
        r for r in t.find_resources("AWS::IAM::Role").values()
        if "ec2.amazonaws.com" in json.dumps(r["Properties"]["AssumeRolePolicyDocument"])
    ]
    assert len(roles) == 1
    return roles[0]


def test_user_data_does_not_use_memcached_endpoint_getatt():
    # CloudFormation can create the launch template before the cluster has an
    # endpoint; ConfigurationEndpoint.* then resolves to "". Looked up at boot.
    user_data = _launch_template_user_data(synth())
    assert "${ElastiCacheCluster.ConfigurationEndpoint" not in user_data
    assert '"Fn::GetAtt": ["ElastiCacheCluster"' not in user_data


def test_user_data_uses_cdk_common_memcached_wait():
    user_data = _launch_template_user_data(synth())
    assert "# MEMCACHED_ENDPOINT_WAIT" not in user_data
    assert "describe-cache-clusters" in user_data
    assert "export MEMCACHED_HOST MEMCACHED_PORT" in user_data
    # the wait must come before elasticache.json is written from its variables
    assert user_data.index("export MEMCACHED_HOST MEMCACHED_PORT") < user_data.index("> /opt/oe/patterns/drupal/elasticache.json")


def test_instance_role_can_describe_its_memcached_cluster():
    role = _instance_role(synth())
    statements = [
        s
        for p in role["Properties"]["Policies"]
        for s in p["PolicyDocument"]["Statement"]
        if "elasticache:DescribeCacheClusters" in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
    ]
    assert len(statements) == 1
    assert statements[0]["Effect"] == "Allow"
    assert '{"Ref": "ElastiCacheCluster"}' in json.dumps(statements[0]["Resource"])


def test_asg_creation_policy_covers_efs_copy_and_memcached_wait():
    asg = synth().find_resources("AWS::AutoScaling::AutoScalingGroup")["Asg"]
    assert asg["CreationPolicy"]["ResourceSignal"]["Timeout"] == "PT30M"


def test_ami_parameter_is_versioned_for_3_3_0():
    params = synth().to_json()["Parameters"]
    assert "AsgAmiIdv330" in params
    assert "AsgAmiIdv320" not in params


def test_secret_files_are_not_world_readable():
    user_data = _launch_template_user_data(synth())
    assert "chmod 640 /opt/oe/patterns/drupal/secret.json /opt/oe/patterns/drupal/salt.txt" in user_data
    assert "chmod 750 /opt/oe/patterns/drupal" in user_data
    assert "chown -R root:www-data /opt/oe/patterns/drupal" in user_data


def test_connect_to_db_keeps_password_off_command_line():
    user_data = _launch_template_user_data(synth())
    assert "--password" not in user_data
    assert 'mysql --defaults-extra-file=\\"$cnf\\"' in user_data
    assert "ssl-ca=/opt/aws/rds/global-bundle.pem" in user_data


def _hash_salt_secret(t):
    secrets = [
        s for s in t.find_resources("AWS::SecretsManager::Secret").values()
        if s["Properties"].get("GenerateSecretString", {}).get("GenerateStringKey") == "hash_salt"
    ]
    assert len(secrets) == 1
    return secrets[0]


def test_hash_salt_is_a_random_secret_not_derived_from_the_stack_id():
    t = synth()
    gen = _hash_salt_secret(t)["Properties"]["GenerateSecretString"]
    assert gen["PasswordLength"] >= 64
    user_data = _launch_template_user_data(t)
    assert "DrupalSalt" not in user_data
    assert "AWS::StackId" not in user_data


def test_instance_role_can_read_the_hash_salt_secret():
    t = synth()
    policies = json.dumps(_instance_role(t)["Properties"]["Policies"])
    assert "HashSaltSecret" in policies


def test_user_data_reads_hash_salt_from_the_secret_and_fails_without_it():
    user_data = _launch_template_user_data(synth())
    assert "HashSaltSecretArn" in user_data or "HashSaltSecret" in user_data
    assert "jq -j .hash_salt > /opt/oe/patterns/drupal/salt.txt" in user_data
    assert "[ ! -s /opt/oe/patterns/drupal/salt.txt ]" in user_data
    assert "cfn-signal --exit-code 1" in user_data


USER_DATA_SOURCE = os.path.join(os.path.dirname(__file__), "..", "..", "drupal", "app_launch_config_user_data.sh")

# Stand-in for the AWS CLI with its real output formats: `--query` with the
# default (json) output prints the value JSON-encoded, so a secret's JSON string
# comes out as a quoted string; `--output text` prints it as is.
FAKE_AWS = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["secretsmanager", "list-secrets"]:
    print("test-stack/hashsalt/secret")
elif args[:2] == ["ssm", "get-parameter"]:
    value = os.environ["FAKE_SECRET_STRING"]
    if "--output" in args and args[args.index("--output") + 1] == "text":
        print(value)
    else:
        print(json.dumps(value))
else:
    sys.exit("unexpected aws call: %s" % args)
'''


def _run_hash_salt_block(tmp_path, secret_string):
    src = open(USER_DATA_SOURCE).read()
    start = src.index('HASH_SALT_SECRET_ARN="${HashSaltSecretArn}"')
    end = src.index("\nfi\n", start) + len("\nfi\n")
    # the block fails the boot through the user data's fail() helper
    helpers = src[src.index("# fail MSG:"):src.index("\n}\n", src.index("need_keys() {")) + 3]
    block = helpers + src[start:end]
    workdir = tmp_path / "drupal"
    workdir.mkdir()
    block = (
        block.replace("/opt/oe/patterns/drupal", str(workdir))
        .replace("${HashSaltSecretArn}", "arn:aws:secretsmanager:us-east-1:111111111111:secret:test-stack/hashsalt/secret-abc")
        .replace("${AWS::StackName}", "test-stack")
        .replace("${AWS::Region}", "us-east-1")
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "aws").write_text(FAKE_AWS)
    (bindir / "cfn-signal").write_text('#!/bin/sh\necho "$@" > "%s"\n' % (tmp_path / "cfn-signal.args"))
    # install -o root -g www-data needs root and a www-data group; just create the file
    (bindir / "install").write_text('#!/bin/sh\nfor last; do :; done\n: > "$last"\n')
    for f in bindir.iterdir():
        f.chmod(0o755)
    env = dict(os.environ, PATH="%s:%s" % (bindir, os.environ["PATH"]), FAKE_SECRET_STRING=secret_string)
    result = subprocess.run(["bash", "-c", block + "\necho BLOCK_DONE\n"], env=env, capture_output=True, text=True)
    salt_file = workdir / "salt.txt"
    salt = salt_file.read_text() if salt_file.exists() else None
    signal = (tmp_path / "cfn-signal.args").read_text() if (tmp_path / "cfn-signal.args").exists() else None
    return result, salt, signal


def test_hash_salt_block_writes_the_secret_value(tmp_path):
    value = "a" * 32 + "B" * 32
    result, salt, signal = _run_hash_salt_block(tmp_path, json.dumps({"hash_salt": value}))
    assert signal is None, result.stderr
    assert "BLOCK_DONE" in result.stdout
    assert salt == value


def test_hash_salt_block_fails_the_boot_when_the_key_is_missing(tmp_path):
    result, salt, signal = _run_hash_salt_block(tmp_path, json.dumps({"other": "x"}))
    assert signal is not None and "--exit-code 1" in signal
    assert result.returncode == 1
    assert "BLOCK_DONE" not in result.stdout
