"""Smoke-test the Streamlit review board against the fixture database."""
from streamlit.testing.v1 import AppTest

from signalscout import config


def test_app_pages_render(pipeline_env):
    from signalscout.stats import prioritize
    from tests.test_pipeline import test_end_to_end
    test_end_to_end(pipeline_env)
    import signalscout.agent.sources as src
    src.fetch_label = lambda d: None           # offline
    prioritize.fetch_label = lambda d: None
    prioritize.run()
    path = str(config.ROOT / "src" / "signalscout" / "app" / "streamlit_app.py")
    for page in ["Signal board", "Signal detail", "Audit log"]:
        at = AppTest.from_file(path, default_timeout=60).run()
        at.sidebar.radio[0].set_value(page).run()
        assert not at.exception, at.exception
