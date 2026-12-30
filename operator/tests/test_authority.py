"""Mapping a tracker's own role names onto the operator's four roles."""

import logging

import pytest

from agentic_operator.policy import authority


def test_the_ladder_is_ordered_least_to_most():
    assert authority.ROLES == ("none", "member", "approver", "owner")


def test_the_default_mapping_lets_a_gitlab_developer_request_work():
    assert authority.resolve("developer", None, "gitlab") == "member"


def test_the_default_mapping_gives_a_reporter_nothing():
    """Conservative by default: a team that wants otherwise says so explicitly."""
    assert authority.resolve("reporter", None, "gitlab") == "none"


def test_github_has_its_own_default_mapping():
    assert authority.resolve("write", None, "github") == "member"
    assert authority.resolve("maintain", None, "github") == "approver"
    assert authority.resolve("triage", None, "github") == "none"


def test_every_level_the_drivers_report_is_mapped_by_default():
    """Otherwise a normal install warns constantly and the warning stops meaning anything."""
    from gitlab.const import AccessLevel

    for level in AccessLevel:
        name = str(level.name).lower()
        assert name in authority.DEFAULTS["gitlab"], f"gitlab default is missing {name}"


def test_a_consumer_mapping_replaces_the_default_rather_than_merging():
    """A partial map means the levels left out were not considered, and must not be assumed."""
    mapping = {"planner": "member"}
    assert authority.resolve("planner", mapping, "gitlab") == "member"
    assert authority.resolve("developer", mapping, "gitlab") == "none"


def test_an_unmapped_role_is_ignored_and_warned_about(caplog):
    """Silence must never grant authority -- but it must not hide a config omission either."""
    with caplog.at_level(logging.WARNING):
        assert authority.resolve("security_champion", {"owner": "owner"}, "gitlab") == "none"
    assert any("not mapped" in r.message for r in caplog.records)


def test_an_account_the_tracker_gives_no_role_is_no_config_omission(caplog):
    """``none`` is the drivers' word for it. Anyone may comment on a public project: warned about
    as unmapped, each of them would send the admin to a map that misses nothing."""
    with caplog.at_level(logging.WARNING):
        assert authority.resolve("none", None, "gitlab") == "none"
        assert authority.resolve("none", {"developer": "member"}, "gitlab") == "none"
    assert not caplog.records


def test_a_known_role_produces_no_warning(caplog):
    with caplog.at_level(logging.WARNING):
        authority.resolve("developer", None, "gitlab")
    assert not caplog.records


def test_a_mapping_to_a_role_the_operator_does_not_have_grants_nothing(caplog):
    """A typo in the consumer's YAML must fail closed, not crash and not be honoured."""
    with caplog.at_level(logging.ERROR):
        assert authority.resolve("developer", {"developer": "administrator"}, "gitlab") == "none"
    assert any("unknown operator role" in r.message for r in caplog.records)


def test_role_names_are_matched_case_insensitively():
    assert authority.resolve("Developer", None, "gitlab") == "member"
    assert authority.resolve("  DEVELOPER  ", None, "gitlab") == "member"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_no_reported_role_is_no_standing(value):
    assert authority.resolve(value, None, "gitlab") == "none"


def test_an_unknown_driver_grants_nothing(caplog):
    """A driver with no default table must not accidentally authorize anyone."""
    with caplog.at_level(logging.WARNING):
        assert authority.resolve("admin", None, "trello") == "none"


def test_the_ladder_nests():
    assert authority.at_least("owner", authority.REQUEST_WORK)
    assert authority.at_least("approver", authority.REQUEST_WORK)
    assert authority.at_least("member", authority.REQUEST_WORK)
    assert not authority.at_least("none", authority.REQUEST_WORK)
    assert not authority.at_least("member", authority.APPROVE_SPEND)


def test_capability_thresholds_are_distinct_rungs():
    """If two capabilities ever collapse onto one rung, a rung has stopped earning its place."""
    assert authority.REQUEST_WORK != authority.APPROVE_SPEND != authority.ADMINISTER
