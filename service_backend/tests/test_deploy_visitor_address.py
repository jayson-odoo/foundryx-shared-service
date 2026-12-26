"""F348: the per-visitor limits count the visitor, not Cloudflare's server.

The public host sits behind Cloudflare. Caddy names the machine that opened the connection in X-Forwarded-For, so
every visitor who came through one Cloudflare server shared one login / link / webchat limit, and a refusal hit
people who did nothing. The deploy script writes the site file, so its output is what is checked here.
"""
import ipaddress
import re

from tests.test_deploy_blue_green_script import STUDIO, STUDIO_PIN, _run, _studio_compose

CLOUDFLARE_HOP = "172.68.10.20"


def _site(tmp_path, **kw):
    result, _calls, _active = _run(tmp_path, **kw)
    assert result.returncode == 0, result.stdout + result.stderr
    return (tmp_path / "site.caddy").read_text()


def test_every_way_to_the_backend_and_the_frontend_names_the_visitor(tmp_path):
    site = _site(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO)
    proxies = re.findall(r"reverse_proxy 127\.0\.0\.1:(\d+) \{\n(.*?)\n\t\t\}", site, re.S)
    ours = [body for port, body in proxies if port != "3300"]  # the studio has its own header
    assert len(ours) == 3  # connector discovery, backend, frontend
    assert all("header_up X-Forwarded-For {vars.visitor_ip}" in body for body in ours)


def test_only_cloudflares_own_servers_may_name_the_visitor(tmp_path):
    """The two matchers are each other's opposite, so a header a visitor writes is never believed."""
    site = _site(tmp_path)
    [ranges] = re.findall(r"^\t@via_cloudflare remote_ip (.+)$", site, re.M)
    [others] = re.findall(r"^\t@not_via_cloudflare not remote_ip (.+)$", site, re.M)
    assert ranges == others
    networks = [ipaddress.ip_network(r) for r in ranges.split()]
    assert all(n.is_global for n in networks)
    assert any(ipaddress.ip_address(CLOUDFLARE_HOP) in n for n in networks if n.version == 4)
    assert re.findall(r"^\tvars (.+)$", site, re.M) == [
        "@via_cloudflare visitor_ip {http.request.header.CF-Connecting-IP}",
        "@not_via_cloudflare visitor_ip {remote_host}",
    ]
