#!/bin/bash

# fail MSG: signal CloudFormation FAILURE and stop instead of running a broken instance
fail() { echo "ERROR: $1"; cfn-signal --exit-code 1 --stack ${AWS::StackName} --resource Asg --region ${AWS::Region}; exit 1; }
# need_keys FILE KEY...: fail unless the JSON in FILE has a value for each KEY (a failed
# fetch leaves FILE empty, and jq -r turns a missing key into "null")
need_keys() {
    local f=$1; shift
    jq -e '. as $o | all($ARGS.positional[]; (($o[.] // "") | tostring) != "")' "$f" --args "$@" >/dev/null \
        || fail "$f has no value for one of: $*"
}

# CloudWatch agent
cat <<EOF > /opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json
{
  "agent": {
    "metrics_collection_interval": 60,
    "run_as_user": "root",
    "logfile": "/opt/aws/amazon-cloudwatch-agent/logs/amazon-cloudwatch-agent.log"
  },
  "metrics": {
    "metrics_collected": {
      "collectd": { "metrics_aggregation_interval": 60 },
      "disk": {
        "measurement": ["used_percent"],
        "metrics_collection_interval": 60,
        "resources": ["*"]
      },
      "mem": {
        "measurement": ["mem_used_percent"],
        "metrics_collection_interval": 60
      }
    },
    "append_dimensions": {
      "ImageId": "\${!aws:ImageId}",
      "InstanceId": "\${!aws:InstanceId}",
      "InstanceType": "\${!aws:InstanceType}",
      "AutoScalingGroupName": "\${!aws:AutoScalingGroupName}"
    }
  },
  "logs": {
    "logs_collected": {
      "files": {
        "collect_list": [
          { "file_path": "/opt/aws/amazon-cloudwatch-agent/logs/amazon-cloudwatch-agent.log", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/opt/aws/amazon-cloudwatch-agent/logs/amazon-cloudwatch-agent.log", "timezone": "UTC" },
          { "file_path": "/var/log/dpkg.log", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/var/log/dpkg.log", "timezone": "UTC" },
          { "file_path": "/var/log/apt/history.log", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/var/log/apt/history.log", "timezone": "UTC" },
          { "file_path": "/var/log/cloud-init.log", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/var/log/cloud-init.log", "timezone": "UTC" },
          { "file_path": "/var/log/cloud-init-output.log", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/var/log/cloud-init-output.log", "timezone": "UTC" },
          { "file_path": "/var/log/auth.log", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/var/log/auth.log", "timezone": "UTC" },
          { "file_path": "/var/log/syslog", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/var/log/syslog", "timezone": "UTC" },
          { "file_path": "/var/log/amazon/ssm/amazon-ssm-agent.log", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/var/log/amazon/ssm/amazon-ssm-agent.log", "timezone": "UTC" },
          { "file_path": "/var/log/amazon/ssm/errors.log", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/var/log/amazon/ssm/errors.log", "timezone": "UTC" },
          { "file_path": "/var/log/apache2/access.log", "log_group_name": "${AsgAppLogGroup}", "log_stream_name": "{instance_id}-/var/log/apache2/access.log", "timezone": "UTC" },
          { "file_path": "/var/log/apache2/error.log", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/var/log/apache2/error.log", "timezone": "UTC" },
          { "file_path": "/var/log/apache2/access-ssl.log", "log_group_name": "${AsgAppLogGroup}", "log_stream_name": "{instance_id}-/var/log/apache2/access-ssl.log", "timezone": "UTC" },
          { "file_path": "/var/log/apache2/error-ssl.log", "log_group_name": "${AsgSystemLogGroup}", "log_stream_name": "{instance_id}-/var/log/apache2/error-ssl.log", "timezone": "UTC" }
        ]
      }
    },
    "log_stream_name": "{instance_id}"
  }
}
EOF
systemctl enable amazon-cloudwatch-agent
systemctl start amazon-cloudwatch-agent

# EFS mount
mkdir -p /mnt/efs
echo "${AppEfs}:/ /mnt/efs efs _netdev 0 0" >> /etc/fstab
mount -a
# retry for up to 5 minutes: a new mount target's DNS name can lag its creation
for i in $(seq 30); do mountpoint -q /mnt/efs && break; sleep 10; mount /mnt/efs; done
# else the codebase and files would be on the root volume, unshared, lost with the instance
mountpoint -q /mnt/efs || fail "EFS ${AppEfs} is not mounted on /mnt/efs"

# First-boot Drupal copy: AMI ships /root/drupal; copy into EFS only on first boot
# (~14.5 min; why a tar-pipe doesn't speed it up: see drupal_stack.py).
# the marker makes the next instance redo a copy that failed part way
COPY_MARKER=/mnt/efs/drupal-copy-incomplete
if [ ! -f /mnt/efs/drupal/index.php ] || [ -e $COPY_MARKER ]; then
  touch $COPY_MARKER
  cp -a /root/drupal /mnt/efs/ || fail "copying the Drupal codebase to EFS failed"
  mkdir -p /mnt/efs/drupal/sites/default/files
  chown -R www-data:www-data /mnt/efs/drupal
  # restore the AMI's root:www-data 440 on settings.php (undone by the chown -R),
  # so the install wizard can't rewrite it out from under settings.local.php
  chown root:www-data /mnt/efs/drupal/sites/default/settings.php
  chmod 440 /mnt/efs/drupal/sites/default/settings.php
  rm -f $COPY_MARKER
  echo "Initial Drupal codebase copied to EFS."
fi

# Symlink Apache docroot at /var/www/app/drupal -> EFS
mkdir -p /var/www/app
rm -rf /var/www/app/drupal
ln -s /mnt/efs/drupal /var/www/app/drupal

# Config sync directory, outside the docroot. Drupal's installer only treats the
# (read-only since 3.1.0) settings.php as verified once it exists; runs every boot.
mkdir -p /mnt/efs/config/sync
chown www-data:www-data /mnt/efs/config/sync

# Pattern integration in settings.local.php (included by the AMI's settings.php):
# separate assignments, not array literals, and PDO::MYSQL_ATTR_SSL_CA as 1009, so
# Drupal's SettingsEditor::rewrite at site install leaves it alone.
cat <<'SETTINGS_LOCAL_EOF' > /mnt/efs/drupal/sites/default/settings.local.php
<?php

/**
 * OE Patterns Drupal pattern integration.
 * Written by EC2 user_data on each instance boot.
 */

$databases['default']['default']['driver'] = 'mysql';
$databases['default']['default']['database'] = 'drupal';
$databases['default']['default']['prefix'] = '';
$databases['default']['default']['collation'] = 'utf8mb4_general_ci';
$databases['default']['default']['namespace'] = 'Drupal\\mysql\\Driver\\Database\\mysql';
$databases['default']['default']['autoload'] = 'core/modules/mysql/src/Driver/Database/mysql/';
$databases['default']['default']['pdo'][1009] = '/opt/aws/rds/global-bundle.pem'; // PDO::MYSQL_ATTR_SSL_CA

if (file_exists('/opt/oe/patterns/drupal/secret.json')) {
  $secret = json_decode(file_get_contents('/opt/oe/patterns/drupal/secret.json'), TRUE);
  $databases['default']['default']['username'] = $secret['username'];
  $databases['default']['default']['password'] = $secret['password'];
}
if (file_exists('/opt/oe/patterns/drupal/db.json')) {
  $db = json_decode(file_get_contents('/opt/oe/patterns/drupal/db.json'), TRUE);
  $databases['default']['default']['host'] = $db['host'];
  $databases['default']['default']['port'] = $db['port'];
}

$settings['hash_salt'] = file_get_contents('/opt/oe/patterns/drupal/salt.txt');

$settings['config_sync_directory'] = '/mnt/efs/config/sync';

// Memcached server registration. To use as the cache backend, run
// `drush en memcache -y` after the site is installed and add
//   $settings['cache']['default'] = 'cache.backend.memcache';
// in a separate file you include from here.
if (!defined('MAINTENANCE_MODE') && file_exists('/opt/oe/patterns/drupal/elasticache.json')) {
  $elasticache = json_decode(file_get_contents('/opt/oe/patterns/drupal/elasticache.json'), TRUE);
  $settings['memcache']['servers'] = [ $elasticache['host'] . ':' . $elasticache['port'] => 'default' ];
}

if (file_exists('/opt/oe/patterns/drupal/hostname.txt')) {
  $hostname = trim(file_get_contents('/opt/oe/patterns/drupal/hostname.txt'));
  $settings['trusted_host_patterns'] = ['^' . preg_quote($hostname) . '$'];
}
SETTINGS_LOCAL_EOF
chown www-data:www-data /mnt/efs/drupal/sites/default/settings.local.php
chmod 444 /mnt/efs/drupal/sites/default/settings.local.php

# Pattern runtime config, read by settings.local.php (www-data) and connect-to-db
# (root). The secrets secret.json and salt.txt are root:www-data 640 in a 750 dir.
mkdir -p /opt/oe/patterns/drupal
chown root:www-data /opt/oe/patterns/drupal
chmod 750 /opt/oe/patterns/drupal

SECRET_ARN="${DbSecretArn}"
echo "$SECRET_ARN" > /opt/oe/patterns/drupal/secret-arn.txt

SECRET_NAME=$(aws secretsmanager list-secrets --query "SecretList[?ARN=='$SECRET_ARN'].Name" --output text)
echo "$SECRET_NAME" > /opt/oe/patterns/drupal/secret-name.txt

OLD_UMASK=$(umask)
umask 077
install -m 0640 -o root -g www-data /dev/null /opt/oe/patterns/drupal/secret.json
aws ssm get-parameter \
    --name "/aws/reference/secretsmanager/$SECRET_NAME" \
    --with-decryption \
    --query Parameter.Value \
| jq -r . > /opt/oe/patterns/drupal/secret.json
umask "$OLD_UMASK"
need_keys /opt/oe/patterns/drupal/secret.json username password

# database
jq -n --arg host "${DbCluster.Endpoint.Address}" --arg port "${DbCluster.Endpoint.Port}" \
   '{host: $host, port: $port}' > /opt/oe/patterns/drupal/db.json

# memcached (always provisioned). The configuration endpoint is looked up at
# boot (MEMCACHED_HOST / MEMCACHED_PORT): see the stack, which replaces the
# placeholder below with oe-patterns-cdk-common's wait_for_endpoint_user_data().
# MEMCACHED_ENDPOINT_WAIT
jq -n --arg host "$MEMCACHED_HOST" --arg port "$MEMCACHED_PORT" \
   '{host: $host, port: $port}' > /opt/oe/patterns/drupal/elasticache.json

# hash_salt: a random value generated once per stack in Secrets Manager, so
# every instance (and every replacement) uses the same salt. Without it Drupal
# cannot start, so fail the boot rather than serve a broken site.
HASH_SALT_SECRET_ARN="${HashSaltSecretArn}"
HASH_SALT_SECRET_NAME=$(aws secretsmanager list-secrets --query "SecretList[?ARN=='$HASH_SALT_SECRET_ARN'].Name" --output text)
OLD_UMASK=$(umask)
umask 077
install -m 0640 -o root -g www-data /dev/null /opt/oe/patterns/drupal/salt.txt
aws ssm get-parameter \
    --name "/aws/reference/secretsmanager/$HASH_SALT_SECRET_NAME" \
    --with-decryption \
    --query Parameter.Value \
    --output text \
| jq -j .hash_salt > /opt/oe/patterns/drupal/salt.txt
umask "$OLD_UMASK"
if [ ! -s /opt/oe/patterns/drupal/salt.txt ] || [ "$(cat /opt/oe/patterns/drupal/salt.txt)" = "null" ]; then
  fail "no hash_salt in ${HashSaltSecretArn}"
fi
echo "${Hostname}" > /opt/oe/patterns/drupal/hostname.txt

# db connect helper
cat <<'CONNECT_EOF' > /usr/local/bin/connect-to-db
#!/usr/bin/env bash
host=$(jq -r '.host' /opt/oe/patterns/drupal/db.json)
port=$(jq -r '.port' /opt/oe/patterns/drupal/db.json)
username=$(jq -r '.username' /opt/oe/patterns/drupal/secret.json)
password=$(jq -r '.password' /opt/oe/patterns/drupal/secret.json)
# Pass the credentials in a private option file, not on the command line,
# where any local user could read the password with ps. mktemp creates it 0600.
cnf=$(mktemp)
trap 'rm -f "$cnf"' EXIT
# ssl-ca: Debian's mysql client (MariaDB 11.8) verifies the server certificate by
# default, so give it the RDS CA bundle Drupal's PDO connection uses too.
printf '[client]\nuser=%s\npassword="%s"\nhost=%s\nport=%s\nssl-ca=/opt/aws/rds/global-bundle.pem\n' "$username" "$password" "$host" "$port" > "$cnf"
# --defaults-extra-file must be mysql's first option; no exec, so the trap runs
mysql --defaults-extra-file="$cnf"
CONNECT_EOF
chmod 755 /usr/local/bin/connect-to-db

# permissions (also corrects any file already present with other owners or
# modes; up to 3.2.0 these were www-data-owned and salt.txt world-readable)
chown -R root:www-data /opt/oe/patterns/drupal
chmod 750 /opt/oe/patterns/drupal
chmod 640 /opt/oe/patterns/drupal/secret.json /opt/oe/patterns/drupal/salt.txt

# self-signed Apache cert (real cert is on the ALB)
openssl req -x509 -nodes -days 3650 -newkey rsa:2048 \
  -keyout /etc/ssl/private/apache-selfsigned.key \
  -out /etc/ssl/certs/apache-selfsigned.crt \
  -subj '/CN=localhost'
systemctl enable apache2 && systemctl start apache2

cfn-signal --exit-code $? --stack ${AWS::StackName} --resource Asg --region ${AWS::Region}
