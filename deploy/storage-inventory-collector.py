#!/usr/bin/env python3
"""Inventario host dello spazio; nessuna rimozione o comando dal browser."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import subprocess as spawn
DEPENDENCIES = {'.venv', 'venv', 'node_modules', 'vendor'}
GENERATED = DEPENDENCIES | {'.git', 'data', 'dist', 'build', '.next', '.cache', '__pycache__', '.pytest_cache'}


def allocated(path: Path) -> int:
    result = spawn.run(['du', '-sx', '-B1', str(path)], capture_output=True, text=True)
    try:
        return int(result.stdout.split()[0])
    except (ValueError, IndexError):
        return 0


def runtime_projects(projects: list[Path]) -> tuple[set[str], int]:
    active, readable = set(), 0
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            command = (entry / 'cmdline').read_bytes().decode(errors='replace')
            cwd = str((entry / 'cwd').resolve(strict=True))
            readable += 1
        except (OSError, RuntimeError):
            continue
        # Non salviamo righe di comando: possono contenere credenziali.
        for project in projects:
            if str(project) in command or cwd == str(project) or cwd.startswith(str(project) + '/'):
                active.add(project.name)
    return active, readable


def scheduled_projects(projects: list[Path]) -> set[str]:
    active = set()
    roots = [Path('/etc/systemd/system'), Path.home()/'.config/systemd/user']
    for root in roots:
        if not root.exists():
            continue
        for file in root.rglob('*'):
            if file.suffix not in {'.service', '.timer'}:
                continue
            try:
                content = file.read_text()
            except (OSError, UnicodeError):
                continue
            for project in projects:
                if str(project) in content:
                    active.add(project.name)
    for command in (['crontab', '-l'], ['docker', 'ps', '--format', '{{.Names}} {{.Mounts}}']):
        try:
            output = spawn.run(command, capture_output=True, text=True, timeout=10).stdout
        except (OSError, spawn.SubprocessError):
            continue
        for project in projects:
            if str(project) in output or project.name in output:
                active.add(project.name)
    return active


def inventory(projects_root: Path) -> dict:
    projects = sorted(p for p in projects_root.iterdir() if p.is_dir() and not p.is_symlink())
    runtime, readable = runtime_projects(projects)
    scheduled = scheduled_projects(projects)
    records = []
    for project in projects:
        dependencies, locks, latest = [], [], 0.0
        for current, dirs, files in os.walk(project, followlinks=False):
            base = Path(current)
            depth = len(base.relative_to(project).parts)
            for name in list(dirs):
                candidate = base / name
                if candidate.is_symlink():
                    dirs.remove(name)
                elif name in DEPENDENCIES:
                    dependencies.append({'path':str(candidate),'bytes':allocated(candidate)})
                    dirs.remove(name)
                elif name in GENERATED or depth >= 4:
                    dirs.remove(name)
            for name in files:
                file = base/name
                if file.is_symlink():
                    continue
                if name in {'package-lock.json','pnpm-lock.yaml','yarn.lock','uv.lock','poetry.lock','requirements.txt','composer.lock'}:
                    locks.append(str(file))
                if file.suffix in {'.py','.js','.ts','.tsx','.jsx','.vue','.go','.rs','.php','.md','.toml','.yaml','.yml'}:
                    try:
                        latest = max(latest, file.stat().st_mtime)
                    except OSError:
                        pass
        commit = spawn.run(['git','-C',str(project),'log','-1','--format=%cs'],capture_output=True,text=True).stdout.strip()
        records.append({'project':project.name,'path':str(project),'bytes':allocated(project),
                        'dependency_bytes':sum(d['bytes'] for d in dependencies),'dependencies':dependencies,
                        'lockfiles':locks,'last_commit':commit or None,
                        'last_source_change':datetime.fromtimestamp(latest,timezone.utc).isoformat() if latest else None,
                        'runtime_reference':project.name in runtime,'service_or_schedule_reference':project.name in scheduled,
                        'classification':'active_evidence' if project.name in runtime|scheduled else 'needs_review'})
    return {'at':datetime.now(timezone.utc).isoformat(),'host_proc_readable':readable,
            'notice':'Assenza di processi o commit recenti non significa progetto inutilizzato. Nessuna cancellazione automatica delle dipendenze.',
            'disk':dict(zip(('total','used','free'),__import__('shutil').disk_usage(projects_root))),
            'projects':sorted(records,key=lambda r:r['bytes'],reverse=True)}



def publish(config: dict) -> dict:
    projects_root=Path(config['projects_root']).resolve()
    audit=inventory(projects_root)
    snapshot={'schema_version':1,'collected_at':audit['at'],
              'total_bytes':audit['disk']['total'],'free_bytes':audit['disk']['free'],
              'projects':[{'name':p['project'][:128], 'bytes':p['bytes'],
                 'dependency_bytes':p['dependency_bytes'], 'activity':p['classification'],
                 'last_commit':p['last_commit']} for p in audit['projects'][:500]],'jobs':[]}
    snapshot['jobs']=collect_jobs(config)
    return snapshot



def collect_jobs(config: dict) -> list:
    snapshot={'jobs':[]}
    for job in config.get('jobs',[])[:32]:
        item={'label':job['label'][:128],'state':'unknown','collected_at':None,
              'eligible_bytes':0,'removed_bytes':0,'error_count':0,'url':job.get('url')}
        try:
            path=Path(job['report'])
            if path.stat().st_size>1048576:
                raise ValueError('Rapporto troppo grande')
            report=json.loads(path.read_text())
            if report.get('schema_version')!=1:
                raise ValueError('Schema non supportato')
            timestamp=datetime.fromisoformat(report['collected_at'])
            if timestamp.tzinfo is None:
                timestamp=timestamp.replace(tzinfo=timezone.utc)
            age=(datetime.now(timezone.utc)-timestamp).total_seconds()
            item['collected_at']=timestamp.isoformat()
            if -300<=age<=172800:
                item['state']=report['state'] if report['state'] in ('ok','running','error','unknown') else 'unknown'
            for field in ('eligible_bytes','removed_bytes','error_count'):
                value=report.get(field,0)
                if isinstance(value,int) and not isinstance(value,bool) and 0<=value<2**63:
                    item[field]=value
        except (KeyError,OSError,TypeError,ValueError):
            pass
        unit=job.get('unit','')
        if re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@-]{0,120}\.service',unit):
            try:
                result=spawn.run(['systemctl','--user','show',unit,'--property=ActiveState,Result'],
                                 capture_output=True,text=True,timeout=5)
                values=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
                if values.get('ActiveState') in ('active','activating'):
                    item['state']='running'
                elif values.get('ActiveState')=='failed' or values.get('Result') not in (None,'success'):
                    item['state']='error';item['error_count']=max(1,item['error_count'])
                elif item['state']=='running':
                    item['state']='unknown'
            except (OSError,spawn.SubprocessError):
                pass
        snapshot['jobs'].append(item)
    return snapshot['jobs']


def update_status(config: dict, snapshot: dict) -> dict:
    result=dict(snapshot)
    result['jobs']=collect_jobs(config)
    return result


def main() -> None:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--status-only',action='store_true',help='Aggiorna solo gli esiti, senza scandire i progetti')
    args=parser.parse_args()
    if args.config.is_symlink() or args.config.stat().st_mode & 0o077:
        raise ValueError('La configurazione deve essere privata (0600)')
    config=json.loads(args.config.read_text())
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.with_suffix('.lock').open('a') as lock:
        os.chmod(lock.name,0o600)
        fcntl.flock(lock,fcntl.LOCK_EX)
        if args.status_only:
            previous=json.loads(args.output.read_text())
            if previous.get('schema_version')!=1 or not isinstance(previous.get('projects'),list):
                raise ValueError('Inventario base non valido')
            snapshot=update_status(config,previous)
        else:
            snapshot=publish(config)
            if args.output.exists():
                try:
                    previous=json.loads(args.output.read_text())
                    snapshot['free_change_bytes']=snapshot['free_bytes']-previous['free_bytes']
                except (ValueError,KeyError,OSError):
                    pass
        import tempfile
        with tempfile.NamedTemporaryFile(mode='w',dir=args.output.parent,delete=False) as handle:
            os.chmod(handle.name,0o600)
            json.dump(snapshot,handle,ensure_ascii=False,indent=2)
            handle.write('\n');temp=Path(handle.name)
        temp.replace(args.output)
    print('Stati aggiornati' if args.status_only else 'Inventario spazio pubblicato: '+str(len(snapshot['projects']))+' progetti')


if __name__=='__main__':
    main()
