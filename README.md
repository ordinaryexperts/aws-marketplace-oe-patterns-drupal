# Drupal on AWS by FOSSonCloud

A FOSSonCloud AWS Marketplace Product

Drupal on AWS by FOSSonCloud is an open-source AWS CloudFormation template + custom AMI that deploys a production-ready Drupal 11 site on AWS, using AWS and Drupal best practices.

## Deploy with an AI agent

AI coding agents (Claude Code, Codex, Kiro, Cursor and others) can deploy this stack for you. Point your agent at the [deploy guide](https://fossoncloud.com/deploy/drupal/) ([Markdown](https://fossoncloud.com/deploy/drupal/index.md)), or install the [FOSSonCloud agent skill](https://github.com/ordinaryexperts/fossoncloud-agent-skills) and ask: "Install Drupal on AWS". The only step you do yourself is subscribing on AWS Marketplace.

## Stack components

* Apache 2.4 + PHP 8.4 (Debian 13)
* Drupal 11.5.1 (composer-installed, baked into the AMI)
* Drush 13 (bundled in the AMI for admin work)
* Aurora MySQL 8.0 (multi-AZ)
* ElastiCache Memcached
* EFS for the Drupal codebase + sites/default/files (shared between instances)

The template provisions Amazon EC2, Amazon VPC, Amazon Aurora, Amazon EFS, Amazon ElastiCache, AWS Secrets Manager, and AWS Route53.

The Drupal codebase ships baked into `/root/drupal` in the AMI. On first instance boot, user_data copies it into EFS (`/mnt/efs/drupal`) and symlinks Apache's docroot at `/var/www/app/drupal`. Subsequent instances see the existing EFS-resident codebase and skip the copy. Customer code edits happen via the Drupal admin UI or by SSM Session Manager onto an instance.

SSL is on by default via an existing ACM certificate on the ALB. Multi-AZ Aurora MySQL provides database high availability. AWS Secrets Manager holds the database credentials, Drupal's `hash_salt` and the Drupal administrator's password.

## Stack diagram

![Drupal on AWS by FOSSonCloud — Architecture](diagram.png)

## Bring-your-own options

* Existing VPC + subnets, or let the stack create a new one
* Existing Secrets Manager secret for the Aurora cluster credentials
* Existing Secrets Manager secret for Drupal's `hash_salt` (`HashSaltArn`, a JSON secret with a `hash_salt` key)
* Existing Secrets Manager secret for the Drupal administrator (`DrupalAdminArn`, a JSON secret with `username` and `password` keys)

## Deployment

Subscribe via the AWS Marketplace product listing, accept the terms, then launch the CloudFormation template. Required parameters:

| Parameter | Description |
|---|---|
| `AlbCertificateArn` | ACM certificate ARN for HTTPS on the ALB (in the deployment region) |
| `DnsHostname` | Hostname the site will be served at (e.g. `drupal.example.com`) |
| `DnsRoute53HostedZoneName` | Route53 hosted zone that owns the `DnsHostname` (e.g. `example.com.`) |

Optional: `NotificationEmail` for SNS deploy notifications (also used as the Drupal administrator's email address), `DbBackupRetentionPeriod`, instance types for ASG/Aurora/Memcached, BYO VPC/secrets. Defaults are sensible for a production-grade single-region deploy.

## First Login

The stack installs Drupal for you (Standard profile), so the Drupal install wizard is never shown and nobody else can claim a new site before you log in.

1. When the stack reaches `CREATE_COMPLETE`, open the `DnsSiteUrlOutput` link from the stack outputs and add `/user/login` (for example `https://drupal.example.com/user/login`).
1. Log in with the username and password stored in the stack's Drupal admin secret in AWS Secrets Manager: the `username` (`admin`) and `password` keys of the secret named `<stack name>/drupaladmin/secret`, or of the secret you passed in the `DrupalAdminArn` parameter. In the Secrets Manager console, open the secret and choose "Retrieve secret value".
1. Change these right away:
   * My account > Edit: your email address and, if you like, a new password. The administrator's email starts as the `NotificationEmail` parameter, or `admin@<DnsRoute53HostedZoneName>` if you left it empty.
   * Configuration > System > Basic site settings: the site name (starts as "Drupal") and the site email address (same starting value as the administrator's).

Changing the password in Drupal does not update the secret, and the stack never resets it: replacing instances, updating the stack or changing `AsgReprovisionString` leaves an installed site, its users and passwords as they are. The secret only holds the password the site was installed with. If you lose the password, open a Session Manager session on an instance and run `cd /var/www/app/drupal && sudo -u www-data ./vendor/bin/drush user:login --uri=https://<DnsHostname>` for a one-time login link.

The instance only installs Drupal when the `drupal` database is empty. A database restored from a snapshot (`DbSnapshotIdentifier`) or one that already holds a site is never installed over. If you pass your own secret as `DrupalAdminArn`, it must have a `password` key; `username` defaults to `admin`.

## Development

See [DEVELOPMENT.md](DEVELOPMENT.md) for the local build / test / publish workflow.

## Upgrading from 2.x

The 3.0.0 release is a major rewrite. See [UPGRADE.md](UPGRADE.md) for the migration path from 2.x deployments.

## Feedback

To post feedback, submit feature ideas, or report bugs, use the [Issues section](https://github.com/ordinaryexperts/aws-marketplace-oe-patterns-drupal/issues) of this GitHub repo.
