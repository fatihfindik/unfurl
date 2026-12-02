"""Collapsible sidebar (SPEC §6.0, D-216): open by default, the `sidebar` cookie keeps
the choice and the server draws the page with it, so nothing jumps while loading."""

import re

import pytest


def html_class(html: str) -> str:
    return re.search(r'<html lang="en" class="([^"]*)">', html).group(1)


def toggle_button(html: str) -> str:
    return re.search(r'<button[^>]*x-data="sidebarToggle".*?</button>', html, re.S).group(0)


def test_the_sidebar_is_open_by_default(auth_client):
    html = auth_client.get("/").text

    assert "sidebar-collapsed" not in html_class(html)
    button = toggle_button(html)
    assert 'aria-expanded="true"' in button
    assert "Collapse sidebar" in button


def test_the_cookie_collapses_it_on_the_server(auth_client):
    auth_client.cookies.set("sidebar", "collapsed")

    html = auth_client.get("/").text

    assert "sidebar-collapsed" in html_class(html)
    button = toggle_button(html)
    assert 'aria-expanded="false"' in button
    assert "Expand sidebar" in button


@pytest.mark.parametrize("value", ["open", "", "COLLAPSED", '"><script>x</script>'])
def test_any_other_cookie_value_means_open(auth_client, value):
    auth_client.cookies.set("sidebar", value)

    html = auth_client.get("/").text

    assert "sidebar-collapsed" not in html_class(html)
    assert "<script>x</script>" not in html


def test_the_button_controls_the_sidebar_and_is_desktop_only(auth_client):
    button = toggle_button(auth_client.get("/").text)

    assert 'aria-controls="main-nav"' in button
    assert "hidden" in button and "md:flex" in button  # phones keep the Menu button


def test_every_menu_link_keeps_its_name_when_collapsed(auth_client):
    # The label is hidden like sr-only (not removed) and shown as a tooltip (D-216).
    auth_client.cookies.set("sidebar", "collapsed")
    html = auth_client.get("/").text

    for label in ["Applications", "Learning", "Documents", "Settings"]:
        assert f'data-nav-tip="{label}"' in html
        assert f"<span data-nav-label>{label}</span>" in html
