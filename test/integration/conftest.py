"""
Pytest configuration and shared fixtures for Drupal integration tests.
"""

import os
from pathlib import Path

import boto3
import pytest
import yaml


def pytest_addoption(parser):
    parser.addoption("--base-url", action="store", default=None,
                     help="Base URL for the application under test")
    parser.addoption("--stack-name", action="store", default=None,
                     help="CloudFormation stack name")
    parser.addoption("--skip-ui", action="store_true", default=False,
                     help="Skip UI/browser tests")


@pytest.fixture(scope="session")
def config():
    config_path = Path(__file__).parent / "config.yaml"
    with open(config_path, "r") as f:
        return yaml.safe_load(f)


@pytest.fixture(scope="session")
def base_url(request, config):
    url = (
        request.config.getoption("--base-url")
        or os.environ.get("TEST_BASE_URL")
        or config["urls"]["base_url"]
    )
    return url.rstrip("/")


@pytest.fixture(scope="session")
def stack_name(request, config):
    return (
        request.config.getoption("--stack-name")
        or os.environ.get("TEST_STACK_NAME")
        or config["aws"]["stack_name"]
    )


@pytest.fixture(scope="session")
def aws_region(config):
    return os.environ.get("AWS_REGION") or config["aws"]["region"]


@pytest.fixture(scope="session")
def cloudformation_client(aws_region):
    return boto3.client("cloudformation", region_name=aws_region)


@pytest.fixture(scope="session")
def stack_outputs(cloudformation_client, stack_name):
    response = cloudformation_client.describe_stacks(StackName=stack_name)
    stack = response["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def pytest_collection_modifyitems(config, items):
    if config.getoption("--skip-ui"):
        skip_ui = pytest.mark.skip(reason="--skip-ui option provided")
        for item in items:
            if "ui" in item.keywords:
                item.add_marker(skip_ui)


@pytest.fixture(scope="session")
def run_on_instance(aws_region, cloudformation_client, stack_name):
    """Run a shell script on an InService instance of the stack's ASG over SSM
    and return its stdout. Scripts must print only results, never secrets."""
    import time

    asg_name = cloudformation_client.describe_stack_resource(
        StackName=stack_name, LogicalResourceId="Asg"
    )["StackResourceDetail"]["PhysicalResourceId"]
    groups = boto3.client("autoscaling", region_name=aws_region).describe_auto_scaling_groups(
        AutoScalingGroupNames=[asg_name]
    )["AutoScalingGroups"]
    instances = [i["InstanceId"] for i in groups[0]["Instances"] if i["LifecycleState"] == "InService"]
    assert instances, f"no InService instance in {asg_name}"
    ssm = boto3.client("ssm", region_name=aws_region)

    def run(script, timeout=120):
        command_id = ssm.send_command(
            InstanceIds=[instances[0]],
            DocumentName="AWS-RunShellScript",
            Parameters={"commands": [script]},
        )["Command"]["CommandId"]
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(3)
            try:
                result = ssm.get_command_invocation(CommandId=command_id, InstanceId=instances[0])
            except ssm.exceptions.InvocationDoesNotExist:
                continue
            if result["Status"] not in ("Pending", "InProgress", "Delayed"):
                assert result["Status"] == "Success", \
                    f"command {result['Status']}: {result['StandardErrorContent'][-1000:]}"
                return result["StandardOutputContent"]
        raise AssertionError(f"command {command_id} timed out")

    return run


@pytest.fixture(scope="session")
def admin_secret_arn(aws_region, stack_name):
    """ARN (not the value) of the Drupal admin secret: the stack keeps it in the
    <stack>-drupaladmin-secret-arn SSM parameter."""
    return boto3.client("ssm", region_name=aws_region).get_parameter(
        Name=f"{stack_name}-drupaladmin-secret-arn"
    )["Parameter"]["Value"]
