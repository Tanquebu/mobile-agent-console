import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path


def module():
    path=Path(__file__).parents[2]/"deploy/storage-inventory-collector.py"
    spec=importlib.util.spec_from_file_location("storage_collector",path)
    result=importlib.util.module_from_spec(spec);spec.loader.exec_module(result)
    return result


def test_collector_exports_only_minimized_project_fields(monkeypatch,tmp_path):
    collector=module()
    monkeypatch.setattr(collector,"inventory",lambda root:{
        "at":datetime.now(UTC).isoformat(),"disk":{"total":100,"free":10},
        "projects":[{"project":"project-a","path":"PRIVATE/PATH","bytes":5,
                     "dependency_bytes":2,"classification":"needs_review","last_commit":None,
                     "dependencies":[{"path":"PRIVATE/DEPENDENCY"}],"lockfiles":["PRIVATE/LOCK"]}]})
    report=tmp_path/"status.json"
    report.write_text(json.dumps({"schema_version":1,"collected_at":datetime.now(UTC).isoformat(),
                                 "state":"ok","removed_bytes":5,"error":"PRIVATE/ERROR"}))
    result=collector.publish({"projects_root":str(tmp_path),"jobs":[{"label":"Archive","report":str(report)}]})
    assert "PRIVATE" not in json.dumps(result)
    assert str(tmp_path) not in json.dumps(result)
    assert result["jobs"][0]["removed_bytes"]==5
    assert result["projects"][0]["activity"]=="needs_review"


def test_missing_domain_status_remains_unknown(monkeypatch,tmp_path):
    collector=module()
    monkeypatch.setattr(collector,"inventory",lambda root:{"at":datetime.now(UTC).isoformat(),
        "disk":{"total":100,"free":10},"projects":[]})
    result=collector.publish({"projects_root":str(tmp_path),"jobs":[{"label":"Archive","report":str(tmp_path/"missing.json")}]})
    assert result["jobs"][0]["state"]=="unknown"


def test_status_only_keeps_project_inventory_and_observes_failed_unit(monkeypatch):
    from types import SimpleNamespace
    collector=module()
    monkeypatch.setattr(collector,"inventory",lambda root:(_ for _ in ()).throw(AssertionError("scansione non consentita")))
    calls=[]
    def run(argv,**kwargs):
        calls.append(argv)
        return SimpleNamespace(stdout="ActiveState=failed\nResult=timeout\n",returncode=0)
    monkeypatch.setattr(collector.spawn,"run",run)
    previous={"schema_version":1,"collected_at":"2026-10-01T00:00:00+00:00","projects":[{"name":"project-a"}],"jobs":[]}
    result=collector.update_status({"jobs":[{"label":"Archive","report":"/missing","unit":"archive.service"}]},previous)
    assert result["collected_at"]==previous["collected_at"]
    assert result["projects"]==previous["projects"]
    assert result["jobs"][0]["state"]=="error" and result["jobs"][0]["error_count"]==1
    assert calls==[["systemctl","--user","show","archive.service","--property=ActiveState,Result"]]
