import importlib.util
import json
import os
import re
import subprocess

import pytest

from tests.unit.test_drupal_stack import _instance_role, _launch_template_user_data, synth

PACKER_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "..", "packer")
INSTALL_SCRIPT = os.path.join(PACKER_DIR, "install-drupal.py")
PACKER_SCRIPT = os.path.join(PACKER_DIR, "debian_13_appinstall.sh")
PASSWORD = "Gen3ratedAdminPassw0rdFromSecret1"
SITE_URL = "https://drupal.example.com"
EMAIL = "admin@example.com"


def load_installer():
    spec = importlib.util.spec_from_file_location("install_drupal", INSTALL_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def installer(monkeypatch):
    module = load_installer()
    monkeypatch.setattr(module, "RETRY_DELAY", 0)
    return module


class FakeDb:
    """Answers the installer's two queries like mysql --batch --skip-column-names."""

    def __init__(self, installer, tables=0, key_value=0, install_task=None, fail=0):
        self.installer = installer
        self.tables = tables
        self.key_value = key_value
        self.install_task = install_task
        self.fail = fail
        self.queries = []

    def __call__(self, sql):
        self.queries.append(sql)
        if self.fail:
            self.fail -= 1
            raise RuntimeError("ERROR 2002 (HY000): Can't connect to server")
        if sql == self.installer.STATE_QUERY:
            return f"{self.tables}\t{self.key_value}\n"
        if sql == self.installer.INSTALL_TASK_QUERY:
            return f"{self.install_task}\n" if self.install_task else ""
        raise AssertionError(sql)


class FakeDrush:
    """Stands in for drush: records calls and the config file it was given."""

    def __init__(self, db=None, install_rc=0, install_output="", generated_password=False, verify="password-ok"):
        self.db = db
        self.install_rc = install_rc
        self.install_output = install_output
        self.generated_password = generated_password
        self.verify = verify
        self.calls = []
        self.configs = []

    def __call__(self, *args, stdin=None):
        self.calls.append((args, stdin))
        if "site:install" in args:
            config = next(a for a in args if a.startswith("--config="))[len("--config="):]
            with open(config) as f:
                self.configs.append((config, oct(os.stat(config).st_mode & 0o777), json.load(f)))
            out = self.install_output
            if self.install_rc == 0:
                # drush prints one-time login links on success
                out += f"[success] Installation complete. ({SITE_URL}/user/reset/1/1700000000/abc/login)\n"
                if self.generated_password:
                    out += "[success] User name: admin  User password: RandomDrushPass\n"
                if self.db:
                    self.db.tables, self.db.key_value, self.db.install_task = 80, 1, 's:4:"done";'
            return subprocess.CompletedProcess(args, self.install_rc, "", out)
        if "php:eval" in args:
            return subprocess.CompletedProcess(args, 0, self.verify + "\n", "")
        raise AssertionError(args)

    def install_calls(self):
        return [c for c in self.calls if "site:install" in c[0]]


def secret_reader(secret):
    calls = []

    def read(region, arn):
        calls.append((region, arn))
        return dict(secret)

    read.calls = calls
    return read


def test_installs_a_fresh_site_with_the_secret_password_in_a_private_config(installer, capsys):
    db = FakeDb(installer)
    drush = FakeDrush(db)
    reader = secret_reader({"username": "admin", "password": PASSWORD})
    assert installer.run("us-east-1", "arn", SITE_URL, EMAIL, query=db, runner=drush, secret_reader=reader) == 0
    [(args, stdin)] = drush.install_calls()
    assert args[1:3] == ("site:install", "standard")
    for expected in ("--yes", f"--uri={SITE_URL}", "--account-name=admin", f"--account-mail={EMAIL}",
                     f"--site-mail={EMAIL}", "--site-name=Drupal"):
        assert expected in args
    # the password only ever travels in the 0600 drush config file, deleted afterwards
    assert not any(PASSWORD in a for a in args)
    assert not any("account-pass" in a for a in args)
    [(config, mode, content)] = drush.configs
    assert mode == "0o600"
    assert content == {"command": {"site": {"install": {"options": {"account-pass": PASSWORD}}}}}
    assert not os.path.exists(config)
    # then the installed admin is checked against the password, given on stdin
    [(verify_args, verify_stdin)] = [c for c in drush.calls if "php:eval" in c[0]]
    assert verify_stdin == PASSWORD + "\n"
    assert not any(PASSWORD in a for a in verify_args)
    out = capsys.readouterr().out
    assert PASSWORD not in out
    assert "/user/reset/" not in out
    assert "administrator: admin" in out


def test_drush_command_line_never_holds_the_password(installer):
    assert not any("pass" in a for a in installer.DRUSH)
    assert installer.DRUSH[:4] == ["runuser", "-u", "www-data", "--"]


def test_installed_site_is_left_alone_without_reading_the_secret(installer):
    db = FakeDb(installer, tables=80, key_value=1, install_task='s:4:"done";')
    drush = FakeDrush(db)
    reader = secret_reader({"password": PASSWORD})
    assert installer.run("us-east-1", "arn", SITE_URL, EMAIL, query=db, runner=drush, secret_reader=reader) == 0
    assert drush.calls == []
    assert reader.calls == []


@pytest.mark.parametrize("key_value,install_task", [
    (1, None),                      # wizard started, never finished
    (1, 's:13:"install_profile_modules";'),
    (0, None),                      # tables that aren't Drupal's
])
def test_database_with_tables_is_never_installed_over(installer, capsys, key_value, install_task):
    # drush site:install drops every table: it must only run on an empty database
    db = FakeDb(installer, tables=12, key_value=key_value, install_task=install_task)
    drush = FakeDrush(db)
    reader = secret_reader({"password": PASSWORD})
    assert installer.run("us-east-1", "arn", SITE_URL, EMAIL, query=db, runner=drush, secret_reader=reader) == 0
    assert drush.calls == []
    assert reader.calls == []
    assert "leaving it alone" in capsys.readouterr().out


def test_unreachable_database_is_retried_then_fails_without_installing(installer, monkeypatch):
    monkeypatch.setattr(installer, "DB_ATTEMPTS", 3)
    db = FakeDb(installer, fail=99)
    drush = FakeDrush(db)
    with pytest.raises(installer.InstallError):
        installer.run("us-east-1", "arn", SITE_URL, EMAIL, query=db, runner=drush, sleep=lambda s: None,
                      secret_reader=secret_reader({"password": PASSWORD}))
    assert len(db.queries) == 3
    assert drush.calls == []


def test_database_that_answers_after_a_while_is_installed(installer):
    db = FakeDb(installer, fail=2)
    drush = FakeDrush(db)
    reader = secret_reader({"password": PASSWORD})
    assert installer.run("us-east-1", "arn", SITE_URL, EMAIL, query=db, runner=drush, sleep=lambda s: None,
                         secret_reader=reader) == 0
    assert len(drush.install_calls()) == 1


def test_install_failures_are_retried_redacted_and_reported(installer, capsys):
    db = FakeDb(installer)
    drush = FakeDrush(db, install_rc=1, install_output=f"[error] could not use {PASSWORD}\n")
    with pytest.raises(installer.InstallError):
        installer.run("us-east-1", "arn", SITE_URL, EMAIL, query=db, runner=drush, sleep=lambda s: None,
                      secret_reader=secret_reader({"password": PASSWORD}))
    assert len(drush.install_calls()) == installer.INSTALL_ATTEMPTS
    out = capsys.readouterr().out
    assert PASSWORD not in out
    assert "********" in out


def test_login_links_are_redacted(installer):
    text = f"ok\n[success] Installation complete. ({SITE_URL}/user/reset/1/17/abc/login)\nmore {PASSWORD}"
    assert installer.redact(text, PASSWORD) == "ok\nmore ********"


def test_a_password_drush_generated_itself_fails_the_install(installer, capsys):
    db = FakeDb(installer)
    drush = FakeDrush(db, generated_password=True)
    with pytest.raises(installer.InstallError):
        installer.install({"password": PASSWORD}, SITE_URL, EMAIL, run=drush)
    assert "RandomDrushPass" not in capsys.readouterr().out


def test_admin_without_the_secret_password_fails_the_install(installer):
    drush = FakeDrush(FakeDb(installer), verify="password-mismatch")
    with pytest.raises(installer.InstallError, match="does not have the secret's password"):
        installer.install({"password": PASSWORD}, SITE_URL, EMAIL, run=drush)


def test_username_defaults_to_admin(installer):
    drush = FakeDrush(FakeDb(installer))
    installer.install({"password": PASSWORD}, SITE_URL, EMAIL, run=drush)
    assert "--account-name=admin" in drush.install_calls()[0][0]


def _fake_aws(tmp_path, monkeypatch, secret_string, rc=0):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    aws = bindir / "aws"
    aws.write_text("#!/bin/sh\nprintf '%s\\n' \"$FAKE_SECRET\"\nexit " + str(rc) + "\n")
    aws.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SECRET", secret_string)


def test_read_secret_returns_the_json(installer, tmp_path, monkeypatch):
    _fake_aws(tmp_path, monkeypatch, json.dumps({"username": "admin", "password": PASSWORD}))
    assert installer.read_secret("us-east-1", "arn") == {"username": "admin", "password": PASSWORD}


@pytest.mark.parametrize("secret_string", [
    json.dumps({"username": "admin"}),
    json.dumps({"username": "admin", "password": ""}),
    "not json " + PASSWORD,
])
def test_secret_without_a_usable_password_fails_without_printing_it(installer, tmp_path, monkeypatch, secret_string):
    _fake_aws(tmp_path, monkeypatch, secret_string)
    with pytest.raises(installer.InstallError) as e:
        installer.read_secret("us-east-1", "arn")
    assert PASSWORD not in str(e.value)


def test_state_queries_check_the_drupal_database_and_install_task(installer):
    assert "table_schema = 'drupal'" in installer.STATE_QUERY
    assert "collection = 'state' AND name = 'install_task'" in installer.INSTALL_TASK_QUERY
    assert installer.INSTALL_TASK_DONE == 's:4:"done";'


def test_ami_bakes_the_installer():
    with open(PACKER_SCRIPT) as f:
        script = f.read()
    with open(os.path.join(PACKER_DIR, "ami.json")) as f:
        ami = json.load(f)
    uploads = [p for p in ami["provisioners"] if p["type"] == "file"]
    assert {"type": "file", "source": "./packer/install-drupal.py", "destination": "/tmp/install-drupal.py"} in uploads
    # uploaded before the shell provisioner that installs it
    assert ami["provisioners"].index(uploads[0]) < next(
        i for i, p in enumerate(ami["provisioners"]) if p.get("script") == "./packer/debian_13_appinstall.sh"
    )
    assert "install -o root -g root -m 700 /tmp/install-drupal.py /root/install-drupal.py" in script
    # drush comes with the baked codebase, mysql client for the state check
    assert '"drush/drush"' in script
    assert "mariadb-client" in script


def test_user_data_installs_before_apache_and_gates_the_signal():
    user_data = json.loads(_launch_template_user_data(synth()))["Fn::Base64"]["Fn::Sub"][0]
    call = '/root/install-drupal.py ${AWS::Region} "${DrupalAdminSecretArn}" "https://${Hostname}" "${AdminEmail}"'
    assert call in user_data
    # after settings.local.php, the DB credentials and hash_salt exist; before Apache serves anything
    assert user_data.index("chmod 444 /mnt/efs/drupal/sites/default/settings.local.php") < user_data.index(call)
    assert user_data.index("chmod 640 /opt/oe/patterns/drupal/secret.json") < user_data.index(call)
    assert user_data.index(call) < user_data.index("systemctl start apache2")
    assert re.search(re.escape(call) + r" \\\n\s+&& systemctl enable apache2 && systemctl start apache2\n\ncfn-signal --exit-code \$\?", user_data)


def test_admin_secret_is_generated_with_the_stack():
    t = synth()
    secret = t.find_resources("AWS::SecretsManager::Secret")["DrupalAdminSecret"]
    gen = secret["Properties"]["GenerateSecretString"]
    assert gen["GenerateStringKey"] == "password"
    assert gen["PasswordLength"] >= 32
    assert json.loads(gen["SecretStringTemplate"]) == {"username": "admin"}
    assert secret["Properties"]["Name"] == {"Fn::Join": ["", [{"Ref": "AWS::StackName"}, "/drupaladmin/secret"]]}
    assert secret["Condition"] == "DrupalAdminSecretArnNotExistsCondition"
    assert "DrupalAdminArn" in t.to_json()["Parameters"]


def test_instance_role_can_read_the_admin_secret():
    policies = json.dumps(_instance_role(synth())["Properties"]["Policies"])
    assert "DrupalAdminSecret" in policies


def test_admin_email_is_the_notification_email_or_admin_at_the_zone():
    variables = json.loads(_launch_template_user_data(synth()))["Fn::Base64"]["Fn::Sub"][1]
    assert variables["AdminEmail"] == {"Fn::If": [
        "NotificationEmailExists",
        {"Ref": "NotificationEmail"},
        {"Fn::Join": ["", ["admin@", {"Ref": "DnsRoute53HostedZoneName"}]]},
    ]}


def test_first_use_instructions_explain_the_login_not_the_wizard():
    value = synth().to_json()["Outputs"]["FirstUseInstructions"]["Value"]
    assert "install wizard" not in value
    assert "/drupaladmin/secret" in value
    assert "/user/login" in value
