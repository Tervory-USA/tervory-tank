"""SQL is constant text: identifiers come from checked helpers and values are parameters."""
import ast
from pathlib import Path

import pytest

import admin
import gold
from chassis.db import schema_for, schema_statement
from chassis.worker import _job_statement

ROOT = Path(__file__).resolve().parents[1]


def test_schema_statement_quotes_only_an_agent_schema():
    assert schema_statement(schema_for("tiger"), "SELECT 1 FROM {schema}.jobs WHERE id = $1") == (
        'SELECT 1 FROM "agent_tiger".jobs WHERE id = $1')
    assert _job_statement("tiger", "UPDATE {schema}.schedules SET x = $1") == 'UPDATE "agent_tiger".schedules SET x = $1'
    assert schema_statement("agent_x", "'{{}}'::jsonb {schema}") == '\'{}\'::jsonb "agent_x"'


@pytest.mark.parametrize("schema", ["tank", "agent_", "agent_X", 'agent_x"; DROP TABLE t; --', "agent_x.jobs",
                                    "public", "", None, "agent_" + "a" * 42])
def test_schema_statement_refuses_anything_else(schema):
    with pytest.raises(ValueError):
        schema_statement(schema, "SELECT 1 FROM {schema}.jobs")


@pytest.mark.parametrize("agent", ["Tiger", "x;y", "", "a" * 42])
def test_job_statement_refuses_a_bad_agent(agent):
    with pytest.raises(ValueError):
        _job_statement(agent, "SELECT 1 FROM {schema}.jobs")


def formatted_sql_calls(path: Path) -> list[int]:
    """Lines where a database call receives an f-string, a concatenation or .format() as its statement."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lines = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"execute", "executemany", "fetch", "fetchrow", "fetchval"} and node.args):
            first = node.args[0]
            if (isinstance(first, ast.JoinedStr) or isinstance(first, ast.BinOp)
                    or (isinstance(first, ast.Call) and isinstance(first.func, ast.Attribute)
                        and first.func.attr == "format")):
                lines.append(node.lineno)
    return lines


@pytest.mark.parametrize("name", ["agents/_chassis/chassis/db.py", "agents/_chassis/chassis/worker.py",
                                  "tank/gold.py", "tank/admin.py"])
def test_no_statement_is_built_at_the_call(name):
    assert formatted_sql_calls(ROOT / name) == []


def test_gold_statements_use_the_one_family_expression():
    source = (ROOT / "tank/gold.py").read_text(encoding="utf-8")
    assert source.count(gold.FAMILY_SQL) == 8  # the constant itself and seven uses in six statements
    assert "{FAMILY_SQL}" not in source


def test_econ_statements_still_contain_their_shared_selects():
    assert admin._CALL_SELECT in admin.LEDGER_CALLS_SINCE_SQL
    assert admin._CALL_SELECT in admin.LEDGER_CALLS_ALL_SQL
    assert admin._OUTCOME_SELECT in admin.OUTCOME_UPSERT_ALL_SQL
    for statement in (admin.LEDGER_CALLS_SINCE_SQL, admin.LEDGER_CALLS_ALL_SQL, admin.OUTCOME_UPSERT_ALL_SQL):
        assert "{" not in statement
