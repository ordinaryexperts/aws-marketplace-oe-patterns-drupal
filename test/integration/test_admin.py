"""
The stack installs Drupal itself at first boot with the administrator from its
Drupal admin secret (<stack>/drupaladmin/secret). These tests check that
administrator on an instance over SSM: the secret is read on the instance and
never printed; the commands print only HTTP status codes and counts.
"""

import re
from urllib.parse import urlparse

DRUSH = "cd /var/www/app/drupal && sudo -u www-data ./vendor/bin/drush"

# Logs in through Apache on the instance (Host: the site's hostname, for
# trusted_host_patterns) with the secret's password and with a wrong one.
# Drupal answers a good login with a redirect (303) and a bad one with the
# form again (200). The password goes to curl on stdin, never on a command line.
LOGIN_CHECK = r"""
set -eu
S=$(aws secretsmanager get-secret-value --region {region} --secret-id '{arn}' --query SecretString --output text)
U=$(printf '%s' "$S" | jq -r .username)
P=$(printf '%s' "$S" | jq -r .password)
unset S
login() {{
  jar=$(mktemp)
  page=$(curl -sk -c "$jar" --resolve '{host}:443:127.0.0.1' 'https://{host}/user/login')
  fbid=$(printf '%s' "$page" | grep -o 'name="form_build_id" value="[^"]*"' | head -1 | sed 's/.*value="//; s/"$//')
  printf '%s' "$1" | curl -sk -b "$jar" -o /dev/null -w '%{{http_code}}' --resolve '{host}:443:127.0.0.1' \
    --data-urlencode "name=$U" --data-urlencode 'pass@-' --data-urlencode 'form_id=user_login_form' \
    --data-urlencode "form_build_id=$fbid" --data-urlencode 'op=Log in' 'https://{host}/user/login'
  rm -f "$jar"
}}
echo "good=$(login "$P") bad=$(login "$P-wrong")"
"""

ACCOUNTS = r"""
$users = \Drupal::entityQuery('user')->accessCheck(FALSE)->condition('uid', 0, '>')->execute();
$admins = \Drupal::entityQuery('user')->accessCheck(FALSE)->condition('roles', 'administrator')->execute();
$uid1 = \Drupal\user\Entity\User::load(1);
echo 'users=' . count($users) . ' admins=' . implode(',', $admins) . ' uid1_admin=' . (int) ($uid1 && $uid1->hasRole('administrator'));
"""


class TestDrupalAdmin:

    def test_admin_login_works_with_the_secret_password(self, run_on_instance, admin_secret_arn, aws_region, base_url):
        host = urlparse(base_url).hostname
        out = run_on_instance(LOGIN_CHECK.format(region=aws_region, arn=admin_secret_arn, host=host)).strip()
        assert out == "good=303 bad=200", out

    def test_only_one_admin_user(self, run_on_instance):
        out = run_on_instance(f"{DRUSH} php:eval \"$(cat <<'PHP'\n{ACCOUNTS}\nPHP\n)\"").strip()
        match = re.search(r"users=(\d+) admins=([\d,]*) uid1_admin=(\d)", out)
        assert match, out
        assert match.group(1) == "1", f"expected only the administrator account: {out}"
        assert match.group(2) == "1", f"expected uid 1 to be the only administrator: {out}"
        assert match.group(3) == "1", out
