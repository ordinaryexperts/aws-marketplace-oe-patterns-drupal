"""
Health and basic connectivity tests for Drupal.
Run after `make deploy` to verify the dev stack is reachable and responding.
"""

import re

import pytest
import requests


class TestDrupalHealth:
    """Infrastructure and basic application health."""

    def test_https_accessible(self, base_url):
        """HTTPS serves Drupal itself.

        The front page is not usable for this: a freshly installed Drupal 11.5
        site's default front page is /admin/welcome, which returns 403 to
        anonymous users. /user/login is reachable anonymously, so check it
        returns 200 with Drupal markup (not an ALB or web server page).
        """
        url = f"{base_url}/user/login"
        response = requests.get(url, timeout=30, allow_redirects=True)
        assert response.status_code == 200, \
            f"Failed to reach {url}: status {response.status_code}"
        assert response.url.startswith("https://"), \
            "Site should redirect to HTTPS"
        assert "drupal" in response.headers.get("X-Generator", "").lower() \
            or "data-drupal-selector" in response.text \
            or "drupalSettings" in response.text, \
            "Response does not look like a Drupal page"

    def test_serves_html(self, base_url):
        response = requests.get(base_url, timeout=30, allow_redirects=True)
        ctype = response.headers.get("Content-Type", "")
        assert "text/html" in ctype, \
            f"Expected HTML content-type, got: {ctype}"

    def test_drupal_x_generator_header(self, base_url, config):
        """Drupal sets X-Generator: Drupal <major> (https://www.drupal.org)."""
        response = requests.get(base_url, timeout=30, allow_redirects=True)
        gen = response.headers.get("X-Generator", "")
        if not gen:
            pytest.skip("X-Generator header not set (may be stripped by CDN)")
        expected_major = config["application"]["expected_version_major"]
        assert f"Drupal {expected_major}" in gen, \
            f"Expected 'Drupal {expected_major}' in X-Generator, got: {gen}"

    def test_install_wizard_is_not_offered(self, base_url):
        """The stack installs Drupal at first boot, so /core/install.php must
        only say Drupal is already installed: no language, profile, database
        or site/admin account form."""
        url = f"{base_url}/core/install.php"
        response = requests.get(url, timeout=30, allow_redirects=True)
        forms = re.findall(r'<form[^>]*id="([^"]*)"', response.text)
        assert not [f for f in forms if f.startswith("install-")], \
            f"{url} offers an install form: {forms}"
        assert "already installed" in response.text.lower(), \
            f"{url} does not say Drupal is already installed (status {response.status_code})"
