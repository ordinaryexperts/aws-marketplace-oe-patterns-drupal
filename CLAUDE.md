# Drupal pattern notes

See DEVELOPMENT.md for the build/test/release workflow and UPGRADE.md for customer upgrade notes.

## Composer: drupal/core, not drupal/core-recommended (since 3.4.0)

`packer/debian_13_appinstall.sh` bakes a Composer project into the AMI. Up to 3.3.0 it required `drupal/core-recommended`, the metapackage that pins core's dependencies to the versions each Drupal release was tested with.

`drupal/core-recommended` 11.5.1 pins `masterminds/html5` to `~2.12.0`, and advisories published on 2026-12-28 affect every html5 release up to 2.13.0 (fixed in 2.13.1; 2.15.1 is current). Composer refuses to install packages with advisories, so the AMI build failed. Drupal core itself allows `^2.12.0`. So from 3.4.0 the baked `composer.json` requires:

- `drupal/core` at exactly `$DRUPAL_VERSION`, and
- `masterminds/html5` at `$HTML5_VERSION` (`^2.15.1`).

To stay as close as possible to core-recommended, the build resolves with core-recommended `$DRUPAL_VERSION`'s pins passed as temporary `composer update --with` constraints. They are not written to `composer.json`; only `masterminds/html5` is left out. The installed set then matches core-recommended apart from html5, and `ralouphie/getallheaders` drops out, since only core-recommended's pin required it. The build runs `composer audit --locked` and fails on any advisory.

**Switch back** once a Drupal release's `drupal/core-recommended` pins `masterminds/html5` >= 2.13.1. Check with `composer show --all drupal/core-recommended <version>`. Then restore `"drupal/core-recommended": "$DRUPAL_VERSION"` in the baked `composer.json`, drop the `drupal/core` and `masterminds/html5` requirements, the `HTML5_VERSION` variable and the `--with` step (`composer update` / `composer install` alone), and say so in the CHANGELOG. Existing sites can switch back the same way: see "Drupal core and masterminds/html5" in UPGRADE.md.

## First-boot install (since 3.4.0)

The instance installs Drupal itself (`packer/install-drupal.py`, baked to `/root/install-drupal.py`), so the install wizard is never public. It only installs into an empty `drupal` database and never logs the admin password. Tests: `cdk/tests/unit/test_first_boot_install.py`, `test/integration/test_admin.py`.
