import re

from jarvis.agent.roster import (
    CLUSTER_COLORS,
    NEUTRAL_COLOR,
    ROSTER,
    AgentStatus,
    clusters,
    color_for,
    get_agent,
    list_agents,
    validate_roster,
)


def test_roster_count_and_validation():
    assert len(ROSTER) == 27
    assert validate_roster() == []


def test_no_duplicates_and_valid_hex():
    slugs = [a.slug.lower() for a in ROSTER]
    assert len(slugs) == len(set(slugs))

    hex_re = re.compile(r"^#[0-9a-fA-F]{6}$")
    for agent in ROSTER:
        assert hex_re.match(agent.color_hex)
        assert agent.color_hex == CLUSTER_COLORS[agent.cluster]
        assert isinstance(agent.status, AgentStatus)


def test_lookup_by_slug_codename_and_alias():
    wm = get_agent("SYSTEM")
    assert wm is not None
    assert wm.slug == "war_machine"

    tc = get_agent("THE COLLECTOR")
    assert tc is not None
    assert tc.slug == "the_collector"

    herc = get_agent("hercules")
    assert herc is not None
    assert herc.codename == "HERCULES"

    assert get_agent("archivist") is tc
    assert get_agent("nonexistent_agent_xyz") is None


def test_color_for_and_cluster_helpers():
    assert color_for("jarvis") == CLUSTER_COLORS["core"]
    assert color_for("unknown_xyz") == NEUTRAL_COLOR
    assert set(clusters()) == set(CLUSTER_COLORS.keys())
    assert len(list_agents("core")) == 1
    assert len(list_agents()) == 27
