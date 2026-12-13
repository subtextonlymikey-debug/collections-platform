"""Client IP: a client-supplied X-Forwarded-For can never choose its own address."""

from __future__ import annotations

import pytest

from app.security.client_ip import rate_limit_subject, resolve_client_ip

PROXY = "10.0.0.5"
REAL = "203.0.113.7"


def test_behind_the_proxy_the_address_the_proxy_appended_is_used():
    assert resolve_client_ip(PROXY, REAL, 1) == REAL


@pytest.mark.parametrize(
    "forged",
    ["1.2.3.4", "1.2.3.4, 5.6.7.8", "8.8.8.8,9.9.9.9,1.1.1.1", "127.0.0.1", "::1"],
)
def test_a_forged_prefix_is_ignored(forged):
    # The client sent `forged`; Caddy appended the real address at the END.
    assert resolve_client_ip(PROXY, f"{forged}, {REAL}", 1) == REAL


def test_with_two_trusted_hops_the_second_from_the_right_is_used():
    assert resolve_client_ip(PROXY, f"6.6.6.6, {REAL}, 10.1.1.1", 2) == REAL


def test_hops_zero_ignores_the_header_completely():
    assert resolve_client_ip("198.51.100.9", "1.2.3.4", 0) == "198.51.100.9"


@pytest.mark.parametrize("header", [None, "", "   ", ",,,"])
def test_no_usable_header_falls_back_to_the_peer(header):
    assert resolve_client_ip(PROXY, header, 1) == PROXY


def test_fewer_entries_than_hops_means_the_proxy_did_not_add_one_so_use_the_peer():
    assert resolve_client_ip(PROXY, REAL, 2) == PROXY


@pytest.mark.parametrize("junk", ["not-an-ip", "1.2.3", "999.1.1.1", "1.2.3.4:80", "<script>"])
def test_an_invalid_chosen_entry_falls_back_to_the_peer_not_to_something_the_client_wrote(junk):
    assert resolve_client_ip(PROXY, f"{REAL}, {junk}", 1) == PROXY


def test_ipv6_is_normalised():
    assert resolve_client_ip(PROXY, "2001:DB8:0:0:0:0:0:1", 1) == "2001:db8::1"


def test_nothing_known_is_none():
    assert resolve_client_ip(None, None, 1) is None
    assert resolve_client_ip("garbage", None, 1) is None


def test_ipv6_clients_share_a_slash_64_bucket():
    a = rate_limit_subject("2001:db8:1:2:aaaa:bbbb:cccc:dddd")
    b = rate_limit_subject("2001:db8:1:2:1111:2222:3333:4444")
    c = rate_limit_subject("2001:db8:1:3::1")
    assert a == b == "2001:db8:1:2::/64"
    assert c != a


def test_ipv4_and_unknown_subjects():
    assert rate_limit_subject("203.0.113.7") == "203.0.113.7"
    assert rate_limit_subject(None) == "unknown"
    assert rate_limit_subject("garbage") == "unknown"
