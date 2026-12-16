import pytest


def pytest_sessionfinish(session, exitstatus):
    terminal = session.config.pluginmanager.getplugin('terminalreporter')
    if not session.testscollected or not terminal or not terminal.stats.get('passed') or any(
            terminal.stats.get(k) for k in ('skipped', 'xfailed', 'xpassed')):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
