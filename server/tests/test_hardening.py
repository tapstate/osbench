"""The agents' database access stays read-only and inside its own data."""
import duckdb
import pytest

from osbench.sandbox import Sandbox
from osbench.tools import Databases, ToolRuntime, _check_mongo


def test_sqlite_cannot_attach(data_dir, tmp_path):
    db = Databases({"cards": {"type": "sqlite", "path": str(data_dir / "toy" / "cards.db")}})
    with pytest.raises(Exception, match="not authorized"):
        db.query("cards", f"ATTACH '{tmp_path / 'evil.db'}' AS e")
    assert not (tmp_path / "evil.db").exists()
    assert db.query("cards", "SELECT COUNT(*) AS n FROM cards") == [{"n": 3}]


def test_duckdb_no_files_outside(tmp_path):
    path = tmp_path / "l.duckdb"
    w = duckdb.connect(str(path))
    w.execute("CREATE TABLE loans (id INT)")
    w.execute("INSERT INTO loans VALUES (1)")
    w.close()
    rt = ToolRuntime(databases=Databases({"lending": {"type": "duckdb", "path": str(path)}}), sandbox=Sandbox(mode="local"))
    assert rt.call("query_db", {"db_name": "lending", "query": "SELECT * FROM loans"}).event["ok"]
    for q in ("SELECT * FROM read_csv('/etc/passwd')", f"COPY loans TO '{tmp_path / 'out.csv'}'",
              "SET enable_external_access = true", "INSTALL httpfs"):
        assert not rt.call("query_db", {"db_name": "lending", "query": q}).event["ok"], q
    assert not (tmp_path / "out.csv").exists()


def test_mongo_write_stages_refused():
    _check_mongo({"collection": "c", "pipeline": [{"$match": {"a": 1}}, {"$group": {"_id": "$a"}}]})
    for bad in ({"collection": "c", "pipeline": [{"$out": "x"}]},
                {"collection": "c", "pipeline": [{"$lookup": {"from": "d", "pipeline": [{"$merge": "y"}], "as": "z"}}]},
                {"collection": "c", "filter": {"$where": "sleep(100)"}},
                {"collection": "c", "pipeline": [{"$facet": {"a": [{"$project": {"x": {"$function": {}}}}]}}]}):
        with pytest.raises(PermissionError):
            _check_mongo(bad)


def test_python_runs_with_nothing_stored():
    """The first tool call can be execute_python, before any result is stored."""
    assert Sandbox(mode="local").run("print(6 * 7)", {}).strip() == "42"
