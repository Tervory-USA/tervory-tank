"""Write case identifiers beside the nightly JUnit artifact, on the controller only."""
import json
from pathlib import Path

from _pytest.junitxml import bin_xml_escape, mangle_test_address


def pytest_addoption(parser):
    parser.addoption("--nightly-report-skips", action="store_true",
                     help="Include skips that fail the command acceptance gate.")


def pytest_configure(config):
    junit = config.getoption("xmlpath")
    if junit and not hasattr(config, "workerinput"):
        config.pluginmanager.register(Summary(Path(junit).with_suffix(".json"),
                                              config.getoption("--nightly-report-skips")))


class Summary:
    def __init__(self, path: Path, report_skips: bool):
        self.path = path
        self.report_skips = report_skips
        self.cases: dict[str, str] = {}

    def record(self, report):
        if report.failed or (self.report_skips and report.skipped):
            # Match pytest's JUnit classname::name, including parametrized classes.
            *parents, name = mangle_test_address(report.nodeid)
            case = "::".join(filter(None, (".".join(parents), bin_xml_escape(name))))
            self.cases[case] = report.outcome.upper()

    def pytest_runtest_logreport(self, report):
        self.record(report)

    def pytest_collectreport(self, report):
        self.record(report)

    def pytest_internalerror(self):
        self.cases["pytest::internal"] = "ERROR"

    def pytest_sessionfinish(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"cases": self.cases}, sort_keys=True), encoding="utf-8")
