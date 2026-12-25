"""Durable, user-scoped engineering plans. No model credentials are persisted."""
from contextlib import contextmanager
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from starlette.exceptions import HTTPException


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def is_batch(plan):
    return len((plan.get("deliveryProgress") or {}).get("titles") or ()) > 1


def is_part_batch(plan):
    build = plan.get("parallelBuild") or {}
    if (not is_batch(plan) or build.get("assembly") or plan.get("motionTask")
            or plan.get("checkpointFile") or plan.get("stageKind") == "diagnostic"):
        return False
    outputs = {Path(name).suffix.lower() for name in plan.get("outputNames", ())}
    return bool(build.get("parts") or ".sldprt" in outputs) and not outputs.intersection({".sldasm", ".slddrw"})


class TaskStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'tasks.sqlite3'
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, owner TEXT, thread TEXT, request_key TEXT, document TEXT, UNIQUE(owner,thread,request_key))')
            db.execute('CREATE TABLE IF NOT EXISTS staged_model_checks (task_id TEXT PRIMARY KEY, request TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS solidworks_deliveries (id TEXT PRIMARY KEY, owner TEXT, thread TEXT, titles TEXT)')
            db.execute('''CREATE TABLE IF NOT EXISTS cad_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT, thread TEXT, request_key TEXT, document TEXT)''')
            db.execute('CREATE TABLE IF NOT EXISTS parameters (owner TEXT, thread TEXT, version INTEGER, document TEXT, PRIMARY KEY(owner,thread))')
            db.execute('CREATE TABLE IF NOT EXISTS parameter_history (owner TEXT, thread TEXT, version INTEGER, document TEXT, PRIMARY KEY(owner,thread,version))')
            db.execute('CREATE TABLE IF NOT EXISTS bindings (owner TEXT, thread TEXT, kind TEXT, name TEXT, document TEXT, PRIMARY KEY(owner,thread,kind))')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def parameters(self, owner, thread):
        with self.connect() as db:
            row = db.execute('SELECT version,document FROM parameters WHERE owner=? AND thread=?', (str(owner), thread)).fetchone()
        return {'version': row['version'], 'rows': json.loads(row['document'])} if row else {'version': 0, 'rows': []}

    def save_parameters(self, owner, thread, version, rows):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT version FROM parameters WHERE owner=? AND thread=?', (str(owner), thread)).fetchone()
            actual = row['version'] if row else 0
            if actual != version:
                raise HTTPException(409, '参数已被更新，请刷新后再保存。')
            db.execute('INSERT OR REPLACE INTO parameters VALUES (?,?,?,?)', (str(owner), thread, version + 1, json.dumps(rows, ensure_ascii=False)))
            db.execute('INSERT INTO parameter_history VALUES (?,?,?,?)', (str(owner), thread, version + 1, json.dumps(rows, ensure_ascii=False)))
        return self.parameters(owner, thread)

    def create(self, owner, thread, request_key, kind, plan, status='awaiting_confirmation', parameters=None):
        params = parameters if parameters is not None else self.parameters(owner, thread)
        with self.connect() as db:
            return self._create(db, owner, thread, request_key, kind, plan, status, params)

    def create_batch(self, owner, thread, plans, parameters, *, auto_execute=False, conversation_intro=""):
        """Publish a complete planning pass atomically, resolving dependencies on replay."""
        created = {}
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for key, kind, plan, preceding in plans:
                if preceding:
                    plan = {**plan, 'dependsOn': created[preceding]['id']}
                status = 'queued' if auto_execute else 'awaiting_confirmation'
                created[key] = self._create(db, owner, thread, key, kind, plan, status, parameters,
                                            conversation_intro=conversation_intro if not created else "")
        return list(created.values())

    def _create(self, db, owner, thread, request_key, kind, plan, status, params, *, conversation_intro=""):
        # A planner submission is never a user's confirmation of a new DWG.
        # This includes direct creates and CAD steps in otherwise automatic batches.
        if kind == 'create' and status == 'queued':
            status = 'awaiting_confirmation'
            conversation_intro = ""
        delivery = None
        check_request = None
        if kind == 'solidworks_mcp' and plan.get('deliveryProgress'):
            progress = plan['deliveryProgress']
            plan = {**plan, 'autoAdvance': True}
            if is_batch(plan):
                check_request = plan.pop('modelCheckRequest', None)
                if check_request:
                    plan.pop('solidworksRequirementReview', None)
            if not plan.get('deliveryId'):
                plan['deliveryId'] = str(uuid4())
                delivery = (plan['deliveryId'], str(owner), thread, json.dumps(progress['titles'], ensure_ascii=False))
        task = dict(id=str(uuid4()), owner=str(owner), thread=thread, kind=kind, status=status,
                    revision=1, createdAt=now(), updatedAt=now(), parameterVersion=params['version'],
                    parameters=params['rows'], plan=plan, result=None, error=None, events=[])
        if kind == 'solidworks_mcp':
            from solidworks_project import attach_project
            attach_project(task, params)
            project = task["plan"].get("mechanicalProject")
            if project and project["mode"] == "motion":
                project["id"] = task["id"]
        if kind == 'solidworks_mcp' and is_part_batch(plan):
            task['partBatch'] = True
        if check_request:
            task['checkAfterDelivery'] = True
        task['events'].append({'at': now(), 'status': status})
        if conversation_intro:
            task['conversationIntro'] = conversation_intro
        if status == 'queued':
            task.update(confirmedRevision=task['revision'], confirmedAt=now(), autoExecute=True)
        inserted = db.execute('INSERT OR IGNORE INTO tasks VALUES (?,?,?,?,?)',
                              (task['id'], str(owner), thread, request_key, json.dumps(task, ensure_ascii=False))).rowcount
        if not inserted:
            row = db.execute('SELECT document FROM tasks WHERE owner=? AND thread=? AND request_key=?',
                             (str(owner), thread, request_key)).fetchone()
            return json.loads(row['document'])
        if check_request:
            db.execute('INSERT INTO staged_model_checks VALUES (?,?)', (task['id'], json.dumps(check_request, ensure_ascii=False)))
        project = task["plan"].get("mechanicalProject", {})
        part_repair = not project and task["plan"].get("staticRepair")
        if project.get("parent") or part_repair:
            parent_id = part_repair["sourceId"] if part_repair else project["parent"]
            parent = db.execute("SELECT document FROM tasks WHERE id=? AND owner=? AND thread=?",
                                (parent_id, str(owner), thread)).fetchone()
            if not parent:
                raise HTTPException(409, "找不到本会话的原始工程。")
            source = json.loads(parent["document"])
            if project.get("mode") in {"resume", "inspect", "repair"} and source.get("projectSuccessor"):
                raise HTTPException(409, "已有后续工程任务，请在最新任务单上继续。")
            if part_repair:
                source["staticRepairChild"] = task["id"]
            elif project["mode"] == "motion":
                source.setdefault("motionChildren", []).append(task["id"])
            else:
                source["projectSuccessor"] = task["id"]
            source["updatedAt"] = now()
            db.execute("UPDATE tasks SET document=? WHERE id=?",
                       (json.dumps(source, ensure_ascii=False), source["id"]))
        if delivery:
            db.execute('INSERT INTO solidworks_deliveries VALUES (?,?,?,?)', delivery)
        if kind != 'clarification':
            previous = db.execute('SELECT id,document FROM tasks WHERE owner=? AND thread=?', (str(owner), thread)).fetchall()
            for item in previous:
                record = json.loads(item['document'])
                if record['status'] == 'awaiting_input':
                    record.update(status='superseded', resolvedBy=task['id'], updatedAt=now())
                    record['events'].append({'at': now(), 'status': 'superseded'})
                    db.execute('UPDATE tasks SET document=? WHERE id=?', (json.dumps(record, ensure_ascii=False), item['id']))
        return task

    def staged_check_request(self, task):
        with self.connect() as db:
            row = db.execute("SELECT request FROM staged_model_checks c JOIN tasks t ON t.id=c.task_id "
                             "WHERE t.id=? AND t.owner=?", (task["id"], str(task["owner"]))).fetchone()
        return json.loads(row["request"]) if row else task["plan"].get("modelCheckRequest")

    def get(self, owner, task_id):
        with self.connect() as db:
            row = db.execute('SELECT document FROM tasks WHERE id=? AND owner=?', (task_id, str(owner))).fetchone()
        if not row:
            raise HTTPException(404, '找不到当前用户的工程任务。')
        return json.loads(row['document'])

    @staticmethod
    def revision_parents(db, owner, thread):
        # A branch retires only reports on its own parent, never a sibling.
        rows = db.execute("""SELECT DISTINCT json_extract(document, '$.plan.revisionBase.taskId')
            FROM tasks WHERE owner=? AND thread=? AND json_extract(document, '$.kind')='create'
            AND json_extract(document, '$.status')='completed'
            AND json_extract(document, '$.result.verified')=1""", (str(owner), thread))
        return {row[0] for row in rows if row[0]}

    def check_report_version(self, owner, thread, source_id, *, db=None):
        if db is None:
            with self.connect() as connection:
                return self.check_report_version(owner, thread, source_id, db=connection)
        if source_id in self.revision_parents(db, owner, thread):
            raise HTTPException(409, '来源图纸的修订版已通过验收，请选中新图后重新生成 WPS 验收报告。')

    def list(self, owner, thread):
        with self.connect() as db:
            rows = db.execute('SELECT document FROM tasks WHERE owner=? AND thread=? ORDER BY rowid DESC LIMIT 100', (str(owner), thread)).fetchall()
            tasks = [json.loads(row['document']) for row in rows]
            if any(task['plan'].get('cadReportSource') for task in tasks):
                parents = self.revision_parents(db, owner, thread)
                for task in tasks:
                    if source := task['plan'].get('cadReportSource'):
                        task['reportOutdated'] = source['taskId'] in parents
        version = self.parameters(owner, thread)['version']
        return [{**task, 'outdated': task['parameterVersion'] != version} for task in tasks]

    def for_request(self, owner, thread, request_key):
        prefix = f"flow:{request_key}:"
        with self.connect() as db:
            rows = db.execute(
                """SELECT document FROM tasks WHERE owner=? AND thread=?
                AND (request_key IN (?,?,?,?) OR substr(request_key, 1, length(?)) = ?) ORDER BY rowid""",
                (str(owner), thread, *(f"{family}:{request_key}" for family in ("solidworks", "cad", "wps", "cad_component")),
                 prefix, prefix),
            ).fetchall()
        return [json.loads(row["document"]) for row in rows]

    def change(self, owner, task_id, mutate):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT document FROM tasks WHERE id=? AND owner=?', (task_id, str(owner))).fetchone()
            if not row:
                raise HTTPException(404, '工程任务不存在。')
            task = json.loads(row['document'])
            previous = task['status']
            mutate(task)
            # Check inside the same write transaction for confirmation, retry and worker claim.
            if previous != task['status'] and task['status'] in ('queued', 'executing'):
                if source := task['plan'].get('cadReportSource'):
                    self.check_report_version(owner, task['thread'], source['taskId'], db=db)
            timestamp = now()
            # CAD review uses updatedAt as a snapshot token. Consecutive writes can
            # share a Windows clock tick, including an acknowledgement and its retry.
            if task['kind'] in ('create', 'modify') and timestamp <= task['updatedAt']:
                timestamp = (datetime.fromisoformat(task['updatedAt']) + timedelta(microseconds=1)).isoformat()
            task['updatedAt'] = timestamp
            status = task['status']
            if status != 'verifying':
                task.pop('acceptanceProgress', None)
            if status != previous:
                task['events'].append({'at': timestamp, 'status': status})
                if status == 'executing':
                    task.setdefault('executionAttempts', []).append({
                        'attempt': task.get('attempt', 0), 'startedAt': timestamp,
                    })
                if previous in {'executing', 'verifying'} and status not in {'executing', 'verifying'}:
                    attempts = task.get('executionAttempts') or []
                    if attempts and not attempts[-1].get('finishedAt'):
                        latest = attempts[-1]
                        elapsed = datetime.fromisoformat(timestamp) - datetime.fromisoformat(latest['startedAt'])
                        latest.update(finishedAt=timestamp, status=status,
                                      durationMs=max(0, round(elapsed.total_seconds() * 1000)))
            db.execute('UPDATE tasks SET document=? WHERE id=?', (json.dumps(task, ensure_ascii=False), task_id))
        return task

    def is_dependency_pending(self, task):
        dependency = task["plan"].get("dependsOn")
        if not dependency:
            return False
        try:
            preceding = self.get(task["owner"], dependency)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return True
        return preceding["thread"] != task["thread"] or preceding["status"] != "completed"

    def confirm(self, owner, task_id, revision):
        def apply(task):
            if task['revision'] != revision:
                raise HTTPException(409, '任务单已变化，请查看新版本后重新确认。')
            if self.parameters(owner, task['thread'])['version'] != task['parameterVersion']:
                raise HTTPException(409, '工程参数已变化，请重新规划并确认，旧任务不可执行。')
            if task['status'] == 'awaiting_confirmation':
                if task['plan'].get('pendingMotion'):
                    raise HTTPException(409, '请先生成运动任务单，再核对并确认。')
                if self.is_dependency_pending(task):
                    raise HTTPException(409, '前置任务完成后才能确认当前任务。')
                task['confirmedRevision'] = revision
                task['confirmedAt'] = now()
                task['status'] = 'queued'
            elif task['status'] not in ('queued', 'executing', 'verifying', 'completed'):
                raise HTTPException(409, '当前任务不可确认。可在任务单查看失败原因和可用操作。')
        return self.change(owner, task_id, apply)

    def state(self, task, status, **values):
        return self.change(task['owner'], task['id'], lambda row: row.update(status=status, **values))

    def retry(self, task, revision, attempt):
        def apply(row):
            if (row['status'] != 'failed' or row.get('retryable') is False
                    or row['revision'] != revision or row.get('confirmedRevision') != revision
                    or row.get('attempt', 0) != attempt):
                raise HTTPException(409, '任务状态已变化，或当前任务无法重试。')
            if self.parameters(row['owner'], row['thread'])['version'] != row['parameterVersion']:
                raise HTTPException(409, '工程参数已变化，请重新规划并确认。')
            row.update(status='queued', error=None, nextAttempt='manual')
        return self.change(task['owner'], task['id'], apply)

    def begin_solidworks_retry(self, task, revision, attempt, unit, generation):
        from solidworks_project import retry_targets

        def reserve(row):
            if (row["revision"] != revision or row.get("attempt", 0) != attempt
                    or row.get("retryGeneration", 0) != generation or unit not in retry_targets(row)):
                raise HTTPException(409, "任务状态已变化，请在最新任务单选择需要重试的项目。")
            if self.parameters(row["owner"], row["thread"]) != {
                "version": row["parameterVersion"], "rows": row["parameters"]
            }:
                raise HTTPException(409, "工程参数已变化，请重新规划并确认。")
            if self.is_dependency_pending(row):
                raise HTTPException(409, "请先完成前置任务，再重试本任务。")
            row.pop("stopRequestedAt", None)
            previous = row.get("continuation") or {}
            for note in row.get("failureNotes", {}).values():
                if note.get("status") == "pending":
                    note["status"] = "stopped"
            row["retryGeneration"] = generation + 1
            row["continuation"] = {"status": "planning", "retryUnit": unit, "generation": generation + 1,
                                   "nextStage": row["status"] == "completed" and previous.get("nextStage", bool(previous))}
        return self.change(task["owner"], task["id"], reserve)

    def record_activity(self, task, run_id, label, status, events):
        if not events:
            return

        def apply(row):
            runs = row.setdefault('activityRuns', {})
            if isinstance(runs, list):
                runs = {run['id']: run for run in runs if isinstance(run, dict) and isinstance(run.get('id'), str)}
                row['activityRuns'] = runs
            runs[run_id] = {'id': run_id, 'model': label, 'status': status, 'events': list(events)}

        self.change(task['owner'], task['id'], apply)

    def claim(self, task):
        claimed = False
        def apply(row):
            nonlocal claimed
            if row['status'] != 'queued':
                return
            if self.parameters(row['owner'], row['thread'])['version'] != row['parameterVersion']:
                raise HTTPException(409, '执行前工程参数已变化，请重新规划。')
            row['status'] = 'executing'
            row['attempt'] = row.get('attempt', 0) + 1
            row.pop('nextAttempt', None)
            for unit in row.get('parallelProgress', {}).values():
                unit.pop('preview', None)
            claimed = True
        self.change(task['owner'], task['id'], apply)
        return claimed

    def all_unfinished(self):
        with self.connect() as db:
            rows = db.execute('SELECT document FROM tasks').fetchall()
        return [json.loads(row['document']) for row in rows if json.loads(row['document'])['status'] in ('queued', 'executing', 'verifying')]

    def queued_dependents(self, task):
        with self.connect() as db:
            rows = db.execute("""
                SELECT document FROM tasks WHERE owner=? AND thread=?
                  AND json_extract(document, '$.status')='queued'
                  AND json_extract(document, '$.plan.dependsOn')=?
            """, (task['owner'], task['thread'], task['id'])).fetchall()
        return [json.loads(row['document']) for row in rows]

    def pending_failure_notes(self):
        with self.connect() as db:
            rows = db.execute("""SELECT document FROM tasks
                WHERE EXISTS (SELECT 1 FROM json_each(document, '$.failureNotes')
                              WHERE json_extract(value, '$.status') = 'pending')""").fetchall()
        return [json.loads(row['document']) for row in rows]

    def pending_solidworks_continuations(self):
        with self.connect() as db:
            rows = db.execute("""SELECT document FROM tasks
                WHERE json_extract(document, '$.continuation.status')='planning'""").fetchall()
        return [json.loads(row['document']) for row in rows]

    def delivery_busy(self, task):
        with self.connect() as db:
            return db.execute("""SELECT 1 FROM tasks WHERE owner=? AND thread=?
                AND json_extract(document, '$.plan.deliveryId')=? AND (
                json_extract(document, '$.status') IN ('queued','executing','verifying')
                OR json_extract(document, '$.continuation.status')='planning') LIMIT 1""",
                (task["owner"], task["thread"], task["plan"]["deliveryId"])).fetchone() is not None

    def running_checks(self):
        with self.connect() as db:
            rows = db.execute("""SELECT document FROM tasks WHERE json_extract(document, '$.modelCheck.status')='running'
                OR json_extract(document, '$.backgroundReview')='running'""")
            return [json.loads(row['document']) for row in rows]

    def stoppable_in_thread(self, owner, thread):
        with self.connect() as db:
            rows = db.execute("""SELECT document FROM tasks WHERE owner=? AND thread=? AND (
                json_extract(document, '$.status') IN ('queued', 'executing', 'verifying')
                OR json_extract(document, '$.continuation.status')='planning'
                OR json_extract(document, '$.modelCheck.status')='running'
                OR json_extract(document, '$.backgroundReview')='running'
                OR EXISTS (SELECT 1 FROM json_each(document, '$.failureNotes')
                           WHERE json_extract(value, '$.status')='pending'))""", (str(owner), thread)).fetchall()
        return [json.loads(row['document']) for row in rows]

    def completed_solidworks_stages_to_advance(self):
        with self.connect() as db:
            rows = db.execute("""SELECT document FROM tasks
                WHERE json_extract(document, '$.kind')='solidworks_mcp'
                  AND json_extract(document, '$.status')='completed'
                  AND json_extract(document, '$.error') IS NULL
                  AND json_extract(document, '$.plan.autoAdvance')=1
                  AND json_extract(document, '$.continuation') IS NULL
                  AND (json_extract(document, '$.plan.deliveryProgress.current')
                    < json_array_length(document, '$.plan.deliveryProgress.titles')
                    OR (json_extract(document, '$.plan.stageKind')='diagnostic'
                      AND json_array_length(document, '$.plan.deliveryProgress.titles')>0))""").fetchall()
        return [json.loads(row['document']) for row in rows]

    def queue_solidworks_continuation(self, source, plan):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current_source = db.execute('SELECT document FROM tasks WHERE id=? AND owner=?',
                                        (source['id'], source['owner'])).fetchone()
            current_source = json.loads(current_source['document']) if current_source else None
            if not current_source or current_source.get('stopRequestedAt'):
                return None
            request = source.get("continuation") or {}
            unit = request.get("retryUnit")
            if unit:
                if current_source.get("continuation") != request or current_source.get("projectSuccessor"):
                    raise HTTPException(409, "重试已取消或当前工程已有后续任务。")
                if self.parameters(source["owner"], source["thread"]) != {
                    "version": source["parameterVersion"], "rows": source["parameters"]
                }:
                    raise HTTPException(409, "规划期间工程参数已变化，请重新规划。")
            parent = source['plan']
            if delivery_id := parent.get('deliveryId'):
                delivery = db.execute('SELECT titles FROM solidworks_deliveries WHERE id=? AND owner=? AND thread=?',
                                      (delivery_id, source['owner'], source['thread'])).fetchone()
                if not delivery:
                    raise HTTPException(409, '找不到原设计阶段计划。')
                from solidworks_project import advances_delivery
                current = parent['deliveryProgress']['current'] + int(advances_delivery(source))
                if plan.get("stageKind") == "diagnostic":
                    raise HTTPException(409, "诊断步骤不能代替交付任务，请继续原设计阶段。")
                plan = {**plan, 'deliveryId': delivery_id, 'autoAdvance': True,
                        'deliveryProgress': {'titles': json.loads(delivery['titles']), 'current': current}}
            task = self._create(db, source['owner'], source['thread'], f"solidworks:continue:{source['id']}",
                                'solidworks_mcp', plan, 'queued',
                                {'version': source['parameterVersion'], 'rows': source['parameters']})
            if unit:
                from solidworks_project import initialize_retry
                initialize_retry(task, source)
                db.execute("UPDATE tasks SET document=? WHERE id=?", (json.dumps(task, ensure_ascii=False), task["id"]))
            rows = db.execute("""SELECT id,document FROM tasks WHERE owner=? AND thread=? AND (id=? OR
                (? AND (json_extract(document, '$.status') IN ('queued', 'awaiting_confirmation')
                     OR json_extract(document, '$.dependencyBlocked')=1)
                   AND json_extract(document, '$.plan.dependsOn')=?))""",
                (source['owner'], source['thread'], source['id'],
                 source['status'] != 'completed' or bool(unit and not request.get("nextStage")), source['id'])).fetchall()
            for item in rows:
                row = json.loads(item['document'])
                if row['id'] == source['id']:
                    row['continuation'] = {'status': 'queued', 'taskId': task['id']}
                else:
                    row['plan']['dependsOn'] = task['id']
                    if row.pop('dependencyBlocked', False):
                        row.update(status='queued', error=None)
                        row['events'].append({'at': now(), 'status': 'queued'})
                row['updatedAt'] = now()
                db.execute('UPDATE tasks SET document=? WHERE id=?', (json.dumps(row, ensure_ascii=False), row['id']))
        return task

    def pin(self, source):
        """Content-addressed template snapshot, shared by plans but never edited."""
        source = Path(source)
        content = source.read_bytes()
        version = hashlib.sha256(content).hexdigest()
        target = self.root / 'templates' / (version + source.suffix.lower())
        target.parent.mkdir(exist_ok=True)
        try:
            with target.open('xb') as stream:
                stream.write(content)
        except FileExistsError:
            if digest(target) != version:
                raise HTTPException(409, '模板快照校验失败。')
        return {'name': source.name, 'digest': version, 'snapshot': str(target)}

    def bind_template(self, owner, thread, kind, name, source):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT name,document FROM bindings WHERE owner=? AND thread=? AND kind=?', (str(owner), thread, kind)).fetchone()
            if row and row['name'] == name:
                pinned = json.loads(row['document'])
                if digest(pinned['snapshot']) != pinned['digest']:
                    raise HTTPException(409, '对话模板快照已损坏，请检查模板。')
                return pinned
            pinned = {**self.pin(source), 'name': name}
            db.execute('INSERT OR REPLACE INTO bindings VALUES (?,?,?,?,?)', (str(owner), thread, kind, name, json.dumps(pinned, ensure_ascii=False)))
        return pinned

    def checkpoint(self, task, result, path):
        record = {'result': result, 'file': str(path), 'digest': digest(path)}
        destination = self.root / (task['id'] + '.result.json')
        pending = destination.with_suffix('.pending')
        pending.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
        pending.replace(destination)
        return record

    def recovered_record(self, task):
        path = self.root / (task['id'] + '.result.json')
        if not path.exists():
            return None
        record = json.loads(path.read_text(encoding='utf-8'))
        if not Path(record['file']).is_file() or digest(record['file']) != record['digest']:
            raise HTTPException(409, '已有成果校验失败，不能自动重试。')
        return record

    def recovered_result(self, task):
        record = self.recovered_record(task)
        return record['result'] if record else None
