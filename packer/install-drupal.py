#!/usr/bin/env python3
"""Install Drupal at first boot, so the public install wizard is never offered.

Baked into the AMI as /root/install-drupal.py (packer/ami.json uploads it,
packer/debian_13_appinstall.sh installs it); the stack's user data runs it
after writing settings.local.php and /opt/oe/patterns/drupal/ and before
Apache starts:

    install-drupal.py REGION ADMIN_SECRET_ARN SITE_URL ADMIN_EMAIL

Until Drupal is installed, /core/install.php lets whoever reaches the site
first configure it and create the administrator account (user 1). This runs
`drush site:install standard` instead, with the administrator username and
password from the stack's Drupal admin secret (the "username" and "password"
keys; Secrets Manager generates the password with the stack).

It never touches a site that already exists. It looks at the database, not at
a flag file, before it does anything:

* the "drupal" database has no tables: a new site, so install it;
* Drupal's install_task state is "done": installed (by this script, the
  install wizard or a restored snapshot), so do nothing;
* there are tables but the install never finished (or they aren't Drupal's):
  do nothing and say so. `drush site:install` drops every table in the
  database, so it only ever runs against an empty one.

If the database can't be reached it retries, then fails without installing.
Instances started together take a lock on EFS and check again once they hold
it, so only one of them installs.

The password is never printed or logged (this script's output goes to
cloud-init-output.log, which is shipped to CloudWatch) and never appears on a
command line: drush reads it from a private config file (drush.yml option
defaults, command.site.install.options.account-pass) that is deleted right
after the install, and the check that the password works reads it on stdin.
drush's own output (which holds one-time login links) is only printed,
redacted, when something fails.
"""

import fcntl
import json
import os
import pwd
import subprocess
import sys
import tempfile
import time

DRUPAL_ROOT = "/var/www/app/drupal"
DRUSH = [
    "runuser", "-u", "www-data", "--",
    "env", "HOME=/tmp",
    f"{DRUPAL_ROOT}/vendor/bin/drush", f"--root={DRUPAL_ROOT}",
]
PATTERN_DIR = "/opt/oe/patterns/drupal"
RDS_CA_BUNDLE = "/opt/aws/rds/global-bundle.pem"
DB_NAME = "drupal"
LOCK_FILE = "/mnt/efs/.drupal-install.lock"
PROFILE = "standard"
SITE_NAME = "Drupal"
DEFAULT_ADMIN_USERNAME = "admin"
# The database answers within seconds on a new stack; allow for a slow start.
DB_ATTEMPTS = 30
INSTALL_ATTEMPTS = 3
RETRY_DELAY = 10

FRESH = "fresh"
INSTALLED = "installed"
INCOMPLETE = "incomplete"

# Drupal's installer sets the install_task state to "done" (PHP-serialized in
# the key_value table) when it finishes; install.php refuses to run after that.
STATE_QUERY = (
    "SELECT COUNT(*), COALESCE(SUM(table_name = 'key_value'), 0)"
    f" FROM information_schema.tables WHERE table_schema = '{DB_NAME}'"
)
INSTALL_TASK_QUERY = (
    f"SELECT value FROM `{DB_NAME}`.key_value"
    " WHERE collection = 'state' AND name = 'install_task'"
)
INSTALL_TASK_DONE = 's:4:"done";'

# Checks the password against user 1's stored hash; the password comes on stdin.
VERIFY_PHP = (
    "$pass = rtrim(file_get_contents('php://stdin'), \"\\n\");"
    " $account = \\Drupal\\user\\Entity\\User::load(1);"
    " echo ($account && \\Drupal::service('password')->check($pass, $account->getPassword()))"
    " ? 'password-ok' : 'password-mismatch';"
)


class InstallError(Exception):
    pass


def log(message):
    print(f"install-drupal: {message}", flush=True)


def redact(text, password):
    """Drop the password and drush's one-time login links from output."""
    if password:
        text = text.replace(password, "********")
    return "\n".join(line for line in text.splitlines() if "/user/reset/" not in line)


def mysql(sql):
    """Run a query as the stack's database user; returns stdout, raises on error."""
    with open(f"{PATTERN_DIR}/db.json") as f:
        db = json.load(f)
    with open(f"{PATTERN_DIR}/secret.json") as f:
        creds = json.load(f)
    # credentials in a private (0600) option file, not on the command line
    fd, cnf = tempfile.mkstemp(prefix="install-drupal-", suffix=".cnf")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(
                "[client]\n"
                f"user={creds['username']}\n"
                f"password=\"{creds['password']}\"\n"
                f"host={db['host']}\n"
                f"port={db['port']}\n"
                f"ssl-ca={RDS_CA_BUNDLE}\n"
            )
        result = subprocess.run(
            ["mysql", f"--defaults-extra-file={cnf}", "--batch", "--skip-column-names",
             "--connect-timeout=10", "-e", sql],
            capture_output=True, text=True,
        )
    finally:
        os.unlink(cnf)
    if result.returncode != 0:
        raise RuntimeError(f"mysql exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def db_state(query=mysql):
    tables, key_value = (int(n) for n in query(STATE_QUERY).split())
    if tables == 0:
        return FRESH
    if key_value and query(INSTALL_TASK_QUERY).strip() == INSTALL_TASK_DONE:
        return INSTALLED
    return INCOMPLETE


def wait_for_db_state(query=mysql, sleep=time.sleep):
    for attempt in range(1, DB_ATTEMPTS + 1):
        try:
            return db_state(query)
        except Exception as e:
            log(f"database check {attempt}/{DB_ATTEMPTS} failed: {e}")
            if attempt < DB_ATTEMPTS:
                sleep(RETRY_DELAY)
    raise InstallError("could not check the database; Drupal was not installed")


def read_secret(region, arn):
    result = subprocess.run(
        ["aws", "secretsmanager", "get-secret-value", "--region", region,
         "--secret-id", arn, "--query", "SecretString", "--output", "text"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise InstallError(f"could not read the Drupal admin secret: {result.stderr.strip()}")
    try:
        secret = json.loads(result.stdout)
    except ValueError:
        raise InstallError("the Drupal admin secret is not a JSON object") from None
    if not isinstance(secret, dict) or not secret.get("password"):
        raise InstallError('the Drupal admin secret has no "password" key')
    return secret


def drush(*args, stdin=None):
    return subprocess.run(
        DRUSH + list(args), input=stdin, capture_output=True, text=True, cwd=DRUPAL_ROOT
    )


def write_drush_config(password):
    """A drush.yml (JSON is YAML) readable only by www-data, holding the password
    as the default for site:install's --account-pass."""
    fd, path = tempfile.mkstemp(prefix="install-drupal-", suffix=".yml")
    with os.fdopen(fd, "w") as f:
        json.dump({"command": {"site": {"install": {"options": {"account-pass": password}}}}}, f)
    try:
        www = pwd.getpwnam("www-data")
        os.chown(path, www.pw_uid, www.pw_gid)
    except (KeyError, PermissionError):
        pass  # unit tests: not root, no www-data
    return path


def install(secret, site_url, admin_email, run=drush):
    username = secret.get("username") or DEFAULT_ADMIN_USERNAME
    password = secret["password"]
    config = write_drush_config(password)
    try:
        result = run(
            f"--config={config}",
            "site:install", PROFILE,
            "--yes",
            f"--uri={site_url}",
            f"--site-name={SITE_NAME}",
            f"--site-mail={admin_email}",
            f"--account-name={username}",
            f"--account-mail={admin_email}",
            "--locale=en",
        )
    finally:
        os.unlink(config)
    if result.returncode != 0:
        output = redact(result.stdout + result.stderr, password).strip()
        raise InstallError(f"drush site:install exited {result.returncode}: {output[-2000:]}")
    # drush only prints a password when it generated one instead of using ours
    if "User password:" in result.stdout + result.stderr:
        raise InstallError("drush did not use the password from the Drupal admin secret")
    check = run(f"--uri={site_url}", "php:eval", VERIFY_PHP, stdin=password + "\n")
    if check.stdout.strip() != "password-ok":
        output = redact(check.stdout + check.stderr, password).strip()
        raise InstallError(f"the installed admin account does not have the secret's password: {output[-2000:]}")
    log(f"installed Drupal ({PROFILE} profile) for {site_url}; administrator: {username}")


def run(region, secret_arn, site_url, admin_email, query=mysql, runner=drush, sleep=time.sleep,
        secret_reader=read_secret):
    """Install Drupal if the database is empty. Call it holding the lock."""
    state = wait_for_db_state(query, sleep)
    if state == INSTALLED:
        log("Drupal is already installed; nothing to do")
        return 0
    if state == INCOMPLETE:
        log(f"the {DB_NAME} database has tables but no finished Drupal install;"
            " leaving it alone (finish or reset the site yourself)")
        return 0
    secret = secret_reader(region, secret_arn)
    for attempt in range(1, INSTALL_ATTEMPTS + 1):
        try:
            install(secret, site_url, admin_email, runner)
            return 0
        except InstallError as e:
            log(f"install attempt {attempt}/{INSTALL_ATTEMPTS} failed: {e}")
            if attempt < INSTALL_ATTEMPTS:
                sleep(RETRY_DELAY)
    raise InstallError("Drupal is not installed")


def main(argv):
    if len(argv) != 5:
        print(f"usage: {argv[0]} REGION ADMIN_SECRET_ARN SITE_URL ADMIN_EMAIL", file=sys.stderr)
        return 2
    _, region, secret_arn, site_url, admin_email = argv
    try:
        # Most boots find an installed site; skip the lock for those.
        if wait_for_db_state() == INSTALLED:
            log("Drupal is already installed; nothing to do")
            return 0
        # Instances launched together share EFS: one installs, the others wait
        # for the lock and then find it installed.
        fd = os.open(LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX)
            return run(region, secret_arn, site_url, admin_email)
        finally:
            os.close(fd)
    except InstallError as e:
        log(f"giving up: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
