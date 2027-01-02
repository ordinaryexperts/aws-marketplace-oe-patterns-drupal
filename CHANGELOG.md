# Unreleased

* Upgrade oe-patterns-cdk-common 4.11.0 -> 4.12.0 (no change to this pattern's template)
* aws-marketplace-utilities provisioning scripts 1.15.0 -> 1.16.1: the AMI no longer contains qemu (`qemu-utils` and the `cloud-image-utils` / `cloud-utils` / `cloud-initramfs-growroot` packages that pulled it in). Root volume growth still works through cloud-init.
* `make update-common` fetches common.mk from aws-marketplace-utilities 1.16.1

# 3.4.0

- **Security:** a new stack no longer serves Drupal's public install wizard (`/core/install.php`). Before, whoever opened the site first could configure it and create the administrator account (user 1) and so take over the site. The instance now installs Drupal at first boot, before Apache starts, with `drush site:install` (Standard profile):
  - Administrator: the `username` (`admin`) and `password` keys of a new Secrets Manager secret the stack creates, `<stack name>/drupaladmin/secret`, with a generated 32-character password. You can pass your own secret instead with the new optional `DrupalAdminArn` parameter (a JSON secret with a `password` key and, optionally, `username`). Log in at `https://<DnsHostname>/user/login`; see "First Login" in the README. The `FirstUseInstructions` output now explains the login instead of pointing to the wizard.
  - Site name "Drupal". The administrator's email and the site email are the `NotificationEmail` parameter, or `admin@<DnsRoute53HostedZoneName>` if it is empty. Change them under My account > Edit and Configuration > Basic site settings. No email is sent.
  - The install script is baked into the AMI (`/root/install-drupal.py`). drush reads the password from a private temporary file, never from the command line, and the script never logs the password or drush's one-time login links.
  - It only installs when the `drupal` database has no tables. A site that is already installed (with this script, the install wizard or a restored snapshot) is left alone: replacing instances, updating the stack or bumping `AsgReprovisionString` never reinstalls Drupal or changes a user or password. A database with tables from an install that never finished is not installed over either (`drush site:install` would drop every table); the instance logs a message and serves the site as before. Instances that start together take a lock on EFS, so only one installs.
  - If Drupal can't be installed (for example the database isn't reachable within 5 minutes), Apache isn't started and the instance signals failure, instead of serving the wizard.
  - The instance role can read the new secret (`secretsmanager:GetSecretValue`). Deleting the stack deletes the secret, like the database and `hash_salt` secrets.
- **Security:** new deployments get `masterminds/html5` 2.15.1, the HTML5 parser Drupal core uses, instead of 2.12.0. Advisories published on 2026-12-28 affect html5 up to 2.13.0 (one high: quadratic CPU on deeply nested markup; several medium, including inert `<script>` tags turned into active ones and sanitizer bypasses through DOM round-trips; fixed in 2.13.1). `drupal/core-recommended` 11.5.1 pins html5 to `~2.12.0`, so the baked `composer.json` now requires `drupal/core` 11.5.1 and `masterminds/html5` `^2.15.1` instead of `drupal/core-recommended`. Every other package is at the version core-recommended 11.5.1 installs. `ralouphie/getallheaders`, which only core-recommended required, is no longer installed. Drupal core is still 11.5.1.
- **Security:** new deployments get `egulias/email-validator` 4.0.7 (3.3.0 shipped 4.0.5). Two high-severity advisories from 2026-12-28 affect it up to 4.0.5 (SMTP command injection through an unfolded CRLF in a quoted local part; quadratic CPU use validating long Unicode domain labels); fixed in 4.0.6. The update command below covers existing sites.
  - **Existing stacks:** the Drupal codebase lives on EFS and is your Composer project, so the new AMI doesn't update it. Update html5 and email-validator yourself, as `www-data` in `/var/www/app/drupal` on an instance (Session Manager); take a backup first:
    ```bash
    cd /var/www/app/drupal
    COMPOSER="sudo -u www-data env COMPOSER_HOME=/tmp/composer-www COMPOSER_PROCESS_TIMEOUT=0 composer"
    CORE_VERSION=$(sudo -u www-data ./vendor/bin/drush status --field=drupal-version)
    $COMPOSER remove --no-update drupal/core-recommended
    $COMPOSER require --no-update "drupal/core:$CORE_VERSION" "masterminds/html5:^2.15.1"
    $COMPOSER update drupal/core-recommended drupal/core masterminds/html5 egulias/email-validator
    $COMPOSER audit
    sudo -u www-data ./vendor/bin/drush updatedb -y
    sudo -u www-data ./vendor/bin/drush cache:rebuild
    ```
    This keeps your core version and every other package, removes the `drupal/core-recommended` metapackage and updates only html5 and email-validator; `composer audit` should then report no advisories. Afterwards, update core with `composer require "drupal/core:<version>" --update-with-all-dependencies`. See "Drupal core and masterminds/html5" in UPGRADE.md, including how to switch back to `drupal/core-recommended` once a Drupal release pins a fixed html5.
- Drupal's `hash_salt` is now a random 64-character value generated once per stack and stored in Secrets Manager (`<stack name>/hashsalt/secret`, or your own secret via the new optional `HashSaltArn` parameter: a JSON secret with a `hash_salt` key). Up to 3.3.0 it was derived from the stack ID, which anyone who knows the stack ARN could reproduce. The salt signs one-time login links, password-reset links and form tokens, so the stack update that introduces it invalidates any one-time login or password-reset links sent before the update, and a form left open in a browser during the update has to be reloaded before it can be submitted. Users who are logged in stay logged in. The salt then stays the same across instance replacements and later updates.
- Integration test `test_https_accessible` now checks `/user/login` (200, Drupal markup) instead of the front page, which is `/admin/welcome` (403 for anonymous users) on a fresh Drupal 11.5 install. Test-only change.
- aws-marketplace-utilities provisioning scripts 1.14.0 -> 1.15.0.
- devenv image 2.8.7 -> 2.8.9 (build and publish tooling only; no change to the deployed stack).
- New integration tests: `/core/install.php` offers no install form and says Drupal is already installed; the administrator can log in with the secret's password (checked on an instance over Session Manager, without printing the secret); the administrator is the only user account. Test-only change.
- Rebuilt AMI with the install script (`/root/install-drupal.py`).
- The user data now references each CloudWatch log group name (which contains the stack name) once and builds the agent's log list in a loop, instead of repeating the names for every log file. It shrinks by about 1.5 KB and stays under EC2's 16 KiB user data limit for stack names up to CloudFormation's 128-character maximum; before, stack names longer than about 50 characters could push it over the limit and fail the launch template with `InvalidUserData.Malformed`. The agent ships the same files to the same log groups.
- Versioned AMI parameter bumped `AsgAmiIdv330` -> `AsgAmiIdv340`.

Upgrading from 3.3.0: the stack update creates the `<stack name>/drupaladmin/secret` secret and replaces the instances. Content, users and settings are kept: they live in the database and on EFS. On a site that is already installed nothing else changes: Drupal is not installed again, no user or password changes, and the new secret's credentials do not work on that site (keep logging in as before). If your stack's Drupal was never installed (the install wizard was never started), the update installs it with the new secret's credentials and the wizard is no longer offered; log in at `https://<DnsHostname>/user/login` as described under "First Login" in the README. If the wizard was started but not finished, the update leaves the database alone; finish the wizard, or empty the `drupal` database and replace the instances (change `AsgReprovisionString`) to have the instance install Drupal.

# 3.3.0

- Move the AMI from Ubuntu 24.04 / PHP 8.3 to Debian 13 (trixie) / PHP 8.4. Debian ships security fixes for its whole package set for free (Ubuntu LTS gates many of them behind Ubuntu Pro). Updating the stack replaces the instances with Debian ones; the Drupal codebase, `sites/default/files` (EFS) and the database are kept.
  - Drupal 11 supports PHP 8.4, but contributed or custom modules and themes that don't may break. Check them (for example with the Upgrade Status module) before updating the stack.
  - The SSH user for the EC2 key pair is now `admin` (was `ubuntu`). Session Manager access is unchanged.
  - The `mysql` command-line client (used by `connect-to-db` and `drush sql:cli`) is now Debian's MariaDB client; `connect-to-db` now verifies the Aurora TLS certificate against the RDS CA bundle.
  - The unused `php-fpm` and the PHP build tools (`php-dev`, `php-pear`) are no longer installed.
- Drupal 11.5.0 -> 11.5.1 for new deployments. 11.5.1 is a security release (SA-CORE-2026-020, critical, information disclosure). On an existing stack the Drupal codebase lives on EFS and is your Composer project, so the new AMI doesn't replace it: update core yourself. On an instance (Session Manager), in `/var/www/app/drupal`, run `sudo -u www-data env COMPOSER_HOME=/tmp/composer-www COMPOSER_PROCESS_TIMEOUT=0 composer require drupal/core-recommended:11.5.1 --update-with-all-dependencies`, then `sudo -u www-data ./vendor/bin/drush updatedb -y` and `sudo -u www-data ./vendor/bin/drush cache:rebuild`. Take a backup first. `COMPOSER_PROCESS_TIMEOUT=0` matters: extracting Drupal core onto EFS takes several minutes, longer than Composer's default 300-second limit, and a timed-out update leaves the site without its `core` directory until you rerun the command (this also applies to the 3.2.0 instructions).
- New deployments' `composer.json` sets Composer's `process-timeout` to 0 for the same reason.
- Tightened permissions on the pattern's runtime config in `/opt/oe/patterns/drupal/`. `secret.json` (database username/password) and `salt.txt` (Drupal `hash_salt`) are now created `root:www-data 0640` under `umask 077` (previously the directory and its files were `www-data:www-data`, `salt.txt` was world-readable `0644`, and `secret.json` was world-readable for a moment before its `chmod 600`). The directory is now `root:www-data 0750`, so no file in it is readable by other users; Drupal (PHP running as `www-data` under Apache) can still read them and root's `connect-to-db` is unchanged. Updating the stack replaces the instances, and the new ones get these permissions. Run `drush` as `www-data` or root, as before.
- `connect-to-db` no longer passes the database password to `mysql` on the command line (`--password=...`), where any local user could read it with `ps`; it now writes the credentials to a private (`0600`) temporary option file, passes it with `--defaults-extra-file` and deletes it when `mysql` exits.
- The Memcached endpoint is now looked up when the instance boots instead of being written into the launch template, where it could be empty if CloudFormation created the template before the cluster had an endpoint. The ASG creation timeout is now 30 minutes (was 25) to allow for the wait.
- oe-patterns-cdk-common 4.7.0 -> 4.11.0. The ASG's system log group (boot and OS logs) now keeps events for 90 days instead of 2 years; on stack update CloudWatch deletes the older events. The application log group still keeps 2 years.
- aws-marketplace-utilities provisioning scripts 1.10.3 -> 1.14.0 (Debian 13 scripts).
- Versioned AMI parameter bumped `AsgAmiIdv320` -> `AsgAmiIdv330`.

# 3.2.0

- Drupal 11.4.4 -> 11.5.0 for new deployments (still PHP 8.3 and MySQL 8.0; 11.5 is the required stepping stone to Drupal 12). On an existing stack the Drupal codebase lives on EFS and is your Composer project, so the new AMI doesn't replace it: update core yourself with `composer require drupal/core-recommended:11.5.0 --update-with-all-dependencies` and then `drush updatedb -y && drush cache:rebuild`.
- oe-patterns-cdk-common 4.5.2 -> 4.7.0: Aurora MySQL `8.0.mysql_aurora.3.04.2` -> `8.0.mysql_aurora.3.10.6` (LTS). Aurora MySQL 3.04 is past end of standard support, and AWS force-upgrades clusters still running it. The stack update upgrades the cluster in place; the database is offline for a few minutes, so run it in a maintenance window.
- devenv 2.8.3 -> 2.8.7
- Versioned AMI parameter bumped `AsgAmiIdv312` -> `AsgAmiIdv320`.

# 3.1.2

- Fixed fresh installs always failing Drupal's installer with "The Settings file is not writable", even though `settings.local.php` already provides working DB credentials. Drupal's installer only skips its own `settings.php`-writable check once `$install_state['settings_verified']` is true, which requires (among other things) `$settings['config_sync_directory']` to point at a directory that exists on disk -- this pattern never set or created one, so that condition could never be satisfied. Combined with the 3.1.0 `settings.php` `root:www-data 440` lock, the installer's writability check always failed and blocked every fresh install. `app_launch_config_user_data.sh` now creates `/mnt/efs/config/sync` (outside the docroot, persisted on EFS) on every boot, and `settings.local.php` sets `$settings['config_sync_directory']` to it.
- Versioned AMI parameter bumped `AsgAmiIdv311` -> `AsgAmiIdv312` (required by Marketplace Catalog API submission for a new template version; the AMI itself is unchanged from 3.1.1 -- this release is template/user_data only).

# 3.1.1

- Fixed `settings.php` root-ownership protection (added in 3.1.0) actually taking effect: `app_launch_config_user_data.sh`'s first-boot `chown -R www-data:www-data /mnt/efs/drupal` was re-owning `settings.php` back to `www-data` right after the AMI-baked `root:www-data 440` copy landed on EFS, silently undoing the 3.1.0 fix on every fresh deployment. Drupal's install wizard could then (and did) overwrite working DB credentials with a blank password mid-install. Ownership is now restored to `root:www-data` immediately after the EFS copy.
- ALB target group health check changed from `/` to `/robots.txt`. ALB health checks send the target's own IP as the Host header, which Drupal's `trusted_host_patterns` rejects with a 400 once a real hostname is configured -- permanently marking the (often only) instance unhealthy. `/robots.txt` is a static file Apache serves directly, bypassing Drupal's bootstrap and the host check.
- Versioned AMI parameter bumped `AsgAmiIdv310` -> `AsgAmiIdv311` (required by Marketplace Catalog API submission for a new template version; the AMI itself is unchanged from 3.1.0 -- this release is template/user_data only).

# 3.1.0

- Drupal 11.3.8 -> 11.4.4 (11.4.4 is a security-only release fixing SA-CORE-2026-010/011/012 -- moderately critical XSS and access-check issues; 11.4.2 was initially targeted but Composer's advisory check correctly refused to install it once the advisories were published, so the target was bumped to the patched release. No PHP/MySQL requirement changes -- still PHP 8.3, Aurora MySQL 8.0).
- Versioned AMI parameter bumped `AsgAmiIdv300` -> `AsgAmiIdv310`.
- `uploadprogress` PHP extension now installed via the `php8.3-uploadprogress` apt package instead of PECL -- `pecl.php.net` has a long history of intermittent DNS/SSL/504 instability that was causing AMI build failures.
- `symfony/runtime` added to Composer's `allow-plugins` -- newer `drush` (13.7.x) pulls it in as a transitive dependency, and Composer 2's plugin-trust model blocks any unlisted Composer plugin.
- ASG `CreationPolicy` timeout increased from 15 to 25 minutes -- the first-boot `user_data` copy of the ~26.5k-file Drupal codebase from the AMI to EFS takes ~12-14 min over NFS, leaving too little margin for the rest of `user_data` to finish and signal within the old window.
- `settings.php` locked to `root:www-data` `440` -- Drupal's install wizard writes a literal `$databases[...]` array into `settings.php` as soon as the "Set up database" form is submitted (even on a failed attempt), silently overwriting the working credentials `settings.local.php` sets. Root ownership stops Drupal (running as `www-data`) from chmod'ing the file back to writable, which a plain `chmod 444` alone does not.

# 3.0.0

Major rewrite. Shipped as a new AWS Marketplace product (the legacy `51c53b7e-fe92-4899-bdcd-b80ccf03de7c` product was Restricted >90 days and AWS Marketplace doesn't accept new versions on those -- see UPGRADE.md).

**Architecture change: bake-into-AMI, drop the CodePipeline**

The 2.x release shipped a CodePipeline + S3 source bucket + CodeBuild + CodeDeploy chain that pulled a Drupal codebase ZIP from S3 and rolled it out to ASG instances. 3.0.0 ships the Drupal codebase pre-baked into the AMI at `/root/drupal` (composer-installed during packer). On first instance boot, user_data copies it into EFS and Apache symlinks `/var/www/app/drupal -> /mnt/efs/drupal`. Same approach the WordPress pattern has used since the start.

What this drops:

* `SourceArtifactBucket`, `PipelineArtifactBucket`, and the BYO-bucket parameters
* `InitializeDefaultDrupal` + `DefaultDrupalSourceUrl` parameters
* CodePipeline + CodeBuild transform project + CodeDeploy application/group + their IAM roles
* CloudFront distribution + cache-invalidation Lambda (was tied to a CodePipeline finalize stage)
* Initialize-default-drupal Lambda + custom resource

What customers get instead:

* Stack creates -> instance boots -> Drupal install wizard appears at the site URL. No pipeline run required.
* Drupal core / contrib / custom code lives in EFS and survives ASG instance replacement.
* Code edits via the Drupal admin UI, or via SSM Session Manager + drush/composer on an instance.
* AMI rebuilds for security patching swap out the kernel + PHP + Apache; the EFS-resident Drupal codebase is preserved.

**Stack components**

* Drupal 11.3.8 (was 9.4.5) -- composer-installed, baked into the AMI
* Drush 13 -- bundled
* PHP 8.3 (was 7.4)
* Ubuntu 24.04 (was 20.04)
* Aurora MySQL 8.0 with `database_name="drupal"` pre-created (was 5.7, no DB pre-created)
* ElastiCache Memcached 1.6 multi-node (was optional, single-node)
* Apache 2.4 with apcu, uploadprogress, intl, opcache, mbstring, gd, mysql, curl, xml, zip
* `oe-patterns-cdk-common` 4.5.1 (was 3.1.0); now uses `AuroraMysql`, `ElasticacheMemcached`, `DbSecret` constructs
* `aws-cdk-lib` 2.225.0 (was 2.20.0)
* devenv image 2.8.3 (was 2.1.3); pip needs `--break-system-packages`
* Packer uses preinstall + postinstall scripts from `aws-marketplace-utilities` 1.6.0

**Breaking changes for existing 2.x deployments**

* New AWS Marketplace product ID. Existing 2.x subscriptions on the legacy product cannot transition automatically. See [UPGRADE.md](UPGRADE.md).
* No more S3-based deploy pipeline. Customers who used `aws s3 cp my-drupal.zip s3://<source-bucket>/drupal.zip` need a different workflow (drush, SSM session).
* No more CloudFront option in the stack.
* `AsgAmiId` -> `AsgAmiIdv300`.
* `SecretArn` parameter renamed to `DbSecretArn` (now provided by `DbSecret` common construct).
* `ElastiCacheEnable` / `ElastiCacheClusterEngineVersion` parameters removed -- Memcached is now always provisioned (default `cache.t4g.micro` x 2 nodes; Memcached requires >=2 nodes for `cross-az` mode in the common construct).

**New behavior**

* `marketplace_config.yaml` replaces the deprecated `plf_config.yaml`. AWS Marketplace submission is via the Catalog API (`make marketplace-submit` / `make marketplace-status`).
* `database_name="drupal"` is created automatically at Aurora cluster creation; install wizard skips the DB-config step.
* `test/integration/` scaffold added (pytest + boto3 + playwright); `make test-integration` runs basic HTTPS / X-Generator checks.
* `oe-patterns-prod` Marketplace ingestion role is `AWSMarketplaceAMIScanning` (the role with the AWS-managed policy attached).
* Branding aligned to "Drupal on AWS by FOSSonCloud".

**Known limitations**

* Memcached is provisioned at the AWS level but the Drupal `memcache` module is not pre-enabled (would break the install bootstrap). After install, run `drush en memcache -y`, then add `$settings['cache']['default'] = 'cache.backend.memcache';` to `sites/default/settings.local.php`.
* No companion `terraform-aws-marketplace-oe-patterns-drupal` module exists; Terraform users would need a wrapper.

# Unreleased (pre-3.0.0; never released)

* Fixing taskcat tests
* CloudFront: forward Drupal https session cookie to origin
* Increase RDS max_allowed_packet parameter to prevent error during MySQL dump imports

# 2.0.0

* Beefing up cleanup script
* Including full guid in append_stack_uuid
* Switching to common VPC construct from OE CDK repo
* Upgrade CDK to 2.20.0
* Reorganizing DrupalStack class code
* Adding output for SourceArtifactBucketName
* Adding uuid to notification topic name
* Upgrading common VPC construct and fixing ALB subnet/healthcheck
* Tweaking AWS Vault references in DEVELOPMENT.md documentation
* Fixing taskcat / docker failure
* Switching to common ASG construct from OE CDK repo
* Switching to common EFS construct from OE CDK repo
* Upgrading to Ubuntu 20.04
* Adding db backup retention parameter
* Using common Makefile tasks
* Upgrading default Drupal site to 9.4.5
* Tightening IAM roles

# 1.0.1

* Updating packages to address CVE-2021-3177
* Upgrading default Drupal site to 9.2.6

# 1.0.0

* AWS::CloudFormation::Interface and other param fixes
* Pass test buckets for each region
* Update supported regions list
* Pass creds in workflow to run clean script
* Fix test params after rename
* CloudFront fixes
* Remove instance types that aren't supported in all regions
* Bump taskcat version
* Add deployment guide
* Parameter name consistency
* make gen-plf - generates Product Load Form info
* CloudFront cache invalidation
* Switch to Aurora MySQL provisioned instead of serverless
* Add apcu and uploadprogress PECL packages
* Update supported regions and taskcat tests
* Fix CloudFront aliases failing in tests
* Update Drupal 9 information in documentation
* Update environment configurations for Drupal in documentation
* Clean up CFN Logical IDs
* Include version in template metadata
* Source artifact bucket and default Drupal initialization copy option

# 0.3.0

* Schedule nightly workflow to test all scenarios
* Test all resources scenario only in main workflow
* Expand test support into other regions
* Update clean up script to cover all regions
* Renaming make targets

# 0.2.0

* DB snapshot and secret ARN rule validation
* Update Github CI to always upload test artifact
* Expand test scenarios
* Add topology diagram to README.md
* Add make publish command to push to s3 distribution bucket
* Add PipelineArtifactBucketName param
* Add AMI copy-image and CFN mappings
* Add CodeBuild appspec.yml generation
* AMI hardening / security checklist
* Encryption
* Trimming down allowed instance types

# 0.1.0

* Initial commit
* Add SSL support
* Add CloudWatch Logs support
* Initial CICD Pipeline
* Do not use custom names for security groups
* Upgrade CDK to 1.36.1
* Add CloudFront support
* Move to us-east-1
* Notifications for deployments
* Elasticache and Cloudfront disabled by default
* Autoscaling alarms triggered by CPU utilization
* Add support for customer VPC configurations
* Custom OE VPC if customer VPC not given
* Adding cleanup script
