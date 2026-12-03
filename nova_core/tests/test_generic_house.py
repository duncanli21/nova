"""generic house: Nova never knows who is talking. No people settings in the config, and what is left of the checks that
were here (the memory ones moved to plugins/memory/tests, the places ones to plugins/places/tests): the child environment
drops the house location. Offline."""


def test_config_has_no_people_settings():
    from speakrail.config import Config
    assert not hasattr(Config(), "memory_people") and not hasattr(Config(), "memory_owner")


def test_child_env_drops_the_house_location(monkeypatch):
    from speakrail import config
    for k in ("HOME_ADDRESS", "HOME_LAT", "HOME_LON"): monkeypatch.setenv(k, "x")
    monkeypatch.setenv("KEEP_ME", "1")
    for env in (config.child_env(),):
        assert [k for k in ("KEEP_ME", "HOME_ADDRESS", "HOME_LAT", "HOME_LON") if k in env] == ["KEEP_ME"]   # names only
