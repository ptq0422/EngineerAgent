import asyncio
from contextlib import asynccontextmanager
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engineering_tasks import TaskStore
from engineering_parameters import bind_geometry, bind_text
from starlette.exceptions import HTTPException


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = TaskStore(self.tmp.name)
        self.owner = str(uuid4())

    def tearDown(self):
        self.tmp.cleanup()

    def create(self, key='request', **kwargs):
        return self.store.create(self.owner, 'chat-A', key, 'create', {'unit': 'mm'}, **kwargs)

    def test_idempotent_and_owner_isolated(self):
        first = self.create()
        self.assertEqual(first['id'], self.create()['id'])
        with self.assertRaises(HTTPException):
            self.store.get(str(uuid4()), first['id'])
        self.assertEqual([], self.store.list(self.owner, 'chat-B'))

    def test_confirmation_version_and_parameter_invalidation(self):
        task = self.create()
        with self.assertRaises(HTTPException):
            self.store.confirm(self.owner, task['id'], 2)
        self.store.save_parameters(self.owner, 'chat-A', 0, [{'name': '孔半径', 'value': '15', 'unit': 'mm', 'source': '设计输入'}])
        with self.assertRaises(HTTPException):
            self.store.confirm(self.owner, task['id'], 1)
        self.assertTrue(self.store.list(self.owner, 'chat-A')[0]['outdated'])

    def test_parameter_optimistic_lock_and_planning_snapshot(self):
        snapshot = self.store.parameters(self.owner, 'chat-A')
        self.store.save_parameters(self.owner, 'chat-A', 0, [])
        with self.assertRaises(HTTPException):
            self.store.save_parameters(self.owner, 'chat-A', 0, [])
        task = self.create(parameters=snapshot)
        self.assertEqual(0, task['parameterVersion'])
        with self.assertRaises(HTTPException):
            self.store.confirm(self.owner, task['id'], 1)

    def test_template_fixed_per_conversation(self):
        source = Path(self.tmp.name) / 'original.dwt'
        source.write_bytes(b'original template')
        one = self.store.bind_template(self.owner, 'chat-A', 'cad', source.name, source)
        source.write_bytes(b'changed template')
        again = self.store.bind_template(self.owner, 'chat-A', 'cad', source.name, source)
        other = self.store.bind_template(self.owner, 'chat-B', 'cad', source.name, source)
        self.assertEqual(one['digest'], again['digest'])
        self.assertNotEqual(one['digest'], other['digest'])
        self.assertEqual(b'original template', Path(one['snapshot']).read_bytes())

    def test_confirm_is_idempotent_and_recovery_checks_file(self):
        task = self.create()
        self.store.confirm(self.owner, task['id'], 1)
        self.assertEqual('queued', self.store.confirm(self.owner, task['id'], 1)['status'])
        artifact = Path(self.tmp.name) / 'result.dwg'
        artifact.write_bytes(b'AC1032artifact')
        self.store.checkpoint(task, {'cadId': task['id']}, artifact)
        reopened = TaskStore(self.tmp.name)
        self.assertEqual(task['id'], reopened.recovered_result(task)['cadId'])
        artifact.write_bytes(b'corrupt')
        with self.assertRaises(HTTPException):
            reopened.recovered_result(task)

    def test_shared_parameter_resolution(self):
        snapshot = {'rows': [{'name': '孔半径', 'value': '2', 'unit': 'cm'}]}
        geometry = bind_geometry({'entities': [{'radius': 1}]}, {'entities.0.radius': '孔半径'}, snapshot, 'mm')
        self.assertEqual(20, geometry['entities'][0]['radius'])
        self.assertEqual('尺寸 2 cm', bind_text('尺寸 {{参数:孔半径}}', snapshot))
        self.assertEqual('尺寸 2cm', bind_text('尺寸 {{孔半径}}cm', snapshot))
        with self.assertRaises(HTTPException):
            bind_geometry({}, {'sourcePath': '孔半径'}, snapshot, 'mm')


class ComponentResourceTests(unittest.TestCase):
    def test_changed_component_source_or_metadata_invalidates_plan(self):
        from agent_workflows import component_resource_digest, verify_component_resources

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'Valve.dwg'
            sidecar = source.with_suffix('.components.json')
            source.write_bytes(b'original-dwg')
            sidecar.write_text('{"VALVE": {"name": "阀门"}}', encoding='utf-8')
            resource = {'name': '阀门', 'source': str(source), 'sha256': component_resource_digest(source)}
            verify_component_resources([resource])

            sidecar.write_text('{"VALVE": {"name": "截止阀"}}', encoding='utf-8')
            with self.assertRaises(HTTPException):
                verify_component_resources([resource])

class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import agent_backend
        import engineering_runtime
        self.app = agent_backend
        self.runtime = engineering_runtime
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = TaskStore(self.root / 'engineering')
        self.owner = uuid4()
        self.patches = [patch.object(self.app, 'STORE', self.store), patch.object(self.runtime, 'STORE', self.store),
                        patch.object(self.app, 'DATA', self.root), patch.object(self.app, 'output_folder', AsyncMock(return_value=None)), patch.object(self.app, 'drawing_unit', AsyncMock(return_value=None)),
                        patch.object(self.app, 'publish_output', AsyncMock(return_value={'savedPath': 'test-output'}))]
        for item in self.patches:
            item.start()
        self.runtime.JOBS.clear()
        self.runtime.QUEUES = {'cad': asyncio.Lock(), 'wps': asyncio.Lock()}

    async def asyncTearDown(self):
        await asyncio.gather(*self.runtime.JOBS.values(), return_exceptions=True)
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    async def planned(self, workspace=None):
        async def model(query, instructions, *tools, **kwargs):
            await tools[0](entities=[{'kind': 'circle', 'points': [[0, 0]], 'radius': 10}], unit='mm')
            return 'planned'
        body = self.app.ChatRequest(user_id=self.owner, thread_id='A', request_id='one',
                                    workspace_path=str(workspace) if workspace else None,
                                    messages=[{'role': 'user', 'content': 'circle'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
            result = await self.app.chat(body)
        self.assertNotIn('cadId', result)
        self.assertEqual('awaiting_confirmation', result['engineeringTask']['status'])
        return result['engineeringTask']

    async def test_bound_workspace_is_the_direct_output_folder(self):
        workspace = self.root / 'project'
        task = await self.planned(workspace)
        self.assertEqual(workspace, Path(task['plan']['outputFolder']))

    async def test_v2_plan_is_saved_for_confirmation_and_execution(self):
        v2 = {
            'plan_version': 2,
            'unit': 'mm',
            'coordinate_system': {'model': 'world', 'sheet': 'paper'},
            'features': [{'id': 'bore', 'kind': 'circle', 'geometry': {
                'center': [10, 20], 'radius': 16,
            }}],
            'operations': [{'id': 'axis', 'kind': 'centerline',
                            'inputs': {'feature_refs': ['bore']}}],
            'requirements': [{'id': 'bore_exists', 'kind': 'entity_exists',
                              'entity_type': 'CIRCLE', 'minimum': 1}],
        }

        async def model(query, instructions, *tools, **kwargs):
            await tools[0](plan=v2)
            return 'planned'

        body = self.app.ChatRequest(user_id=self.owner, thread_id='V2', request_id='v2',
                                    messages=[{'role': 'user', 'content': 'plan'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
            result = await self.app.chat(body)

        task = result['engineeringTask']
        self.assertEqual('awaiting_confirmation', task['status'])
        self.assertEqual('world', task['plan']['planV2']['coordinate_system']['model'])
        self.assertEqual('paper', task['plan']['planV2']['coordinate_system']['sheet'])
        self.assertEqual(['bore', 'axis.bore.x', 'axis.bore.y'], task['plan']['callOutputs'])
        self.assertEqual('CIRCLE', task['plan']['requirements'][0]['expected']['entity_type'])

    async def test_user_acceptance_rejects_an_incomplete_plan_before_confirmation(self):
        from copy import deepcopy

        base = {
            'views': [{'id': 'front', 'kind': 'front', 'origin': [0, 0]},
                      {'id': 'top', 'kind': 'top', 'parent_view': 'front', 'origin': [0, 80]}],
            'features': [
                {'id': 'plate', 'kind': 'rectangular_plate', 'view': 'front', 'geometry': {'width': 100, 'height': 60}},
                {'id': 'bores', 'kind': 'hole_pattern', 'view': 'front',
                 'geometry': {'diameter': 6, 'centers': [[10, 10], [30, 10], [50, 10]]}},
                {'id': 'slots', 'kind': 'slot_pattern', 'view': 'front',
                 'geometry': {'width': 10, 'height': 6, 'origins': [[15, 30], [35, 30]]}},
            ],
            'operations': [
                {'id': 'edge', 'kind': 'plate_edge_view', 'inputs': {'view': 'top', 'outline': 'plate'},
                 'parameters': {'thickness': 8}},
                {'id': 'axis', 'kind': 'centerline', 'inputs': {'view': 'front', 'feature_refs': ['bores_1']}},
            ],
            'requirements': [{'id': 'model_slot_check', 'kind': 'entity_exists', 'view': 'front',
                              'expected': {'entity_type': 'Polyline', 'minimum': 2}}],
        }
        requirement = '验收：正视图 3 个圆孔、正视图 4 个矩形槽、正视图 2 条中心线；俯视图。'

        async def submit(raw, request_id, expected_status, history=(), current=requirement):
            async def model(query, instructions, *tools, **kwargs):
                result = await tools[0](plan=raw)
                if expected_status == 'rejected':
                    self.assertEqual('count_mismatch', result['coverage'][1]['status'])
                    self.assertEqual(2, result['coverage'][1]['planned'])
                else:
                    self.assertEqual('awaiting_confirmation', result['status'])
                return '计划已生成。'

            body = self.app.ChatRequest(user_id=self.owner, thread_id='COVERAGE', request_id=request_id,
                                        messages=[*history, {'role': 'user', 'content': current}])
            with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
                return await self.app.chat(body)

        rejected = await submit(base, 'incomplete', 'rejected')
        self.assertIn('「正视图 4 个矩形槽」要求 4 项，任务单实际规划 2 项', rejected['text'])
        self.assertNotIn('engineeringTask', rejected)
        self.assertEqual([], self.store.list(self.owner, 'COVERAGE'))

        complete = deepcopy(base)
        complete['features'][2]['geometry']['origins'].extend([[55, 30], [75, 30]])
        response = await submit(complete, 'complete', 'ready', history=[{'role': 'user', 'content': '验收：99 个矩形槽'}])
        submitted = response['engineeringTask']['plan']
        self.assertEqual([3, 4, 2, 1], [row['planned'] for row in submitted['coverage']])
        slot_rule = next(row for row in submitted['requirements'] if row['id'] == 'request_coverage_2')
        self.assertEqual('request_coverage', slot_rule['kind'])
        self.assertEqual(['slots_1', 'slots_2', 'slots_3', 'slots_4'], [group[0]['output'] for group in slot_rule['expected']['groups']])

        followup = await submit(base, 'clarification', 'rejected', history=[
            {'role': 'user', 'content': requirement}, {'role': 'assistant', 'content': '请先确认以下事项。\n板厚？'},
        ], current='新建图纸确认\n板厚（板厚是多少？）：8 mm')
        self.assertIn('「正视图 4 个矩形槽」要求 4 项，任务单实际规划 2 项', followup['text'])

    async def test_compact_plate_plan_expands_cutouts_patterns_and_axes(self):
        outer_notches = [
            {'edge': 'bottom', 'start': 120, 'width': 24, 'depth': 16},
            {'edge': 'top', 'start': 160, 'width': 28, 'depth': 16},
            *[{'edge': edge, 'start': start, 'width': 20, 'depth': 20}
              for edge in ('left', 'right') for start in (52, 128)],
        ]
        plan = {'plan_version': 2, 'unit': 'mm', 'features': [
            {'id': 'plate', 'kind': 'notched_plate',
             'geometry': {'width': 320, 'height': 200, 'notches': outer_notches}},
            {'id': 'mounting', 'kind': 'hole_pattern',
             'geometry': {'diameter': 12, 'grid': {'x': [40, 88, 136, 184, 232, 280], 'y': [30, 170]}}},
            {'id': 'small', 'kind': 'hole_pattern',
             'geometry': {'diameter': 8, 'grid': {'x': [65, 125, 195, 255], 'y': [83, 117]}}},
            {'id': 'slots', 'kind': 'slot_pattern',
             'geometry': {'width': 28, 'height': 10, 'grid': {'x': [52, 116, 180, 244], 'y': [55, 133]}}},
        ], 'operations': [
            {'id': 'axes', 'kind': 'centerline', 'inputs': {'feature_refs': ['mounting']},
             'parameters': {'extension': 1.5, 'layer': 'CENTER'}},
        ]}

        async def model(query, instructions, *tools, **kwargs):
            result = await tools[0](plan=plan)
            self.assertEqual('awaiting_confirmation', result["status"])
            return 'planned'

        body = self.app.ChatRequest(user_id=self.owner, thread_id='PATTERNS', request_id='compact',
                                    messages=[{'role': 'user', 'content': 'Create a 2D plate.'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
            response = await self.app.chat(body)
        task = response['engineeringTask']['plan']
        calls = task['calls']

        self.assertEqual(53, len(calls))
        self.assertEqual([[0, 0], [120, 0], [120, 16], [144, 16], [144, 0],
                          [320, 0], [320, 52], [300, 52], [300, 72], [320, 72],
                          [320, 128], [300, 128], [300, 148], [320, 148], [320, 200],
                          [188, 200], [188, 184], [160, 184], [160, 200], [0, 200],
                          [0, 148], [20, 148], [20, 128], [0, 128], [0, 72], [20, 72],
                          [20, 52], [0, 52]], calls[0][1]['vertices'])
        self.assertEqual(20, sum(name == 'draw_circle' for name, _ in calls))
        self.assertEqual(9, sum(name == 'draw_polyline' and args['closed'] for name, args in calls))
        self.assertEqual(24, sum(name == 'draw_line' and args['layer'] == 'CENTER' for name, args in calls))
        self.assertEqual([[244, 133], [272, 133], [272, 143], [244, 143]],
                         calls[task['callOutputs'].index('slots_8')][1]['vertices'])
        self.assertEqual({'start': [31, 30], 'end': [49, 30], 'layer': 'CENTER'},
                         calls[task['callOutputs'].index('axes.mounting_1.x')][1])

    async def test_iteration_limit_returns_a_task_if_already_created(self):
        async def model(query, instructions, *tools, **kwargs):
            await tools[0](entities=[{'kind': 'circle', 'points': [[0, 0]], 'radius': 10}])
            raise self.app.ReActIterationLimit()

        body = self.app.ChatRequest(user_id=self.owner, thread_id='LIMIT', request_id='created',
                                    messages=[{'role': 'user', 'content': 'Create a circle.'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
            response = await self.app.chat(body)
        self.assertEqual('awaiting_confirmation', response['engineeringTask']['status'])
        self.assertNotIn('cadId', response)

    async def test_iteration_limit_reports_last_plan_rejection(self):
        async def model(query, instructions, *tools, **kwargs):
            await tools[0](entities=[])
            raise self.app.ReActIterationLimit()

        body = self.app.ChatRequest(user_id=self.owner, thread_id='LIMIT', request_id='rejected',
                                    messages=[{'role': 'user', 'content': 'Create a circle.'}])
        with patch.object(self.app, 'ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model):
            with self.assertRaises(HTTPException) as error:
                await self.app.chat(body)
        self.assertEqual(422, error.exception.status_code)
        self.assertIn("至少需要一个几何实体", error.exception.detail)
        self.assertEqual([], self.store.list(self.owner, 'LIMIT'))

    async def test_create_workflow_draws_confirmed_stages_in_order(self):
        from cad_create_workflow import cad_workflow
        operations = []

        @asynccontextmanager
        async def service(_):
            yield object()

        async def tool(_, name, /, **args):
            operations.append(name)
            if name == 'drawing_new':
                return {'name': 'draft'}
            if name == 'drawing_save':
                Path(args['new_path']).write_bytes(b'AC1032test')
                return {'name': 'saved'}
            if name == 'system_variable':
                return {'value': 4}
            return {'handle': str(len(operations))}

        result = await cad_workflow(service, tool, self.root,
            [('draw_polyline', {}), ('draw_circle', {}), ('draw_circle', {})],
            '毫米', 4, None, stages=[{'title': '主体', 'entity_count': 1}, {'title': '孔位', 'entity_count': 2}])
        self.assertEqual(3, result['entities'])
        self.assertEqual(['draw_polyline', 'draw_circle', 'draw_circle', 'drawing_save'],
                         [name for name in operations if name.startswith('draw_') or name == 'drawing_save'])

    async def test_create_workflow_filters_entity_requirements_by_view(self):
        from cad_create_workflow import cad_workflow

        @asynccontextmanager
        async def service(_):
            yield object()

        async def tool(_, name, /, **args):
            if name == 'drawing_new':
                return {'name': 'draft'}
            if name == 'drawing_save':
                Path(args['new_path']).write_bytes(b'AC1032test')
                return {'name': 'saved'}
            if name == 'drawing_entity_catalog':
                return {'entities': [
                    {'handle': 'A', 'type': 'AcDbCircle', 'layer': '0'},
                    {'handle': 'B', 'type': 'AcDbCircle', 'layer': '0'},
                ]}
            if name == 'system_variable':
                return {'value': 4}
            if name == 'layer_list':
                return {'layers': []}
            if name == 'draw_circle':
                return {'handle': 'A'}
            return {}

        with self.assertRaises(HTTPException) as error:
            await cad_workflow(
                service, tool, self.root, [('draw_circle', {'center': [0, 0], 'radius': 5})],
                '毫米', 4, None, call_outputs=['front_bore'], call_views=['front'],
                requirements=[{'id': 'two_front_circles', 'kind': 'entity_exists', 'view': 'front',
                               'expected': {'entity_type': 'CIRCLE', 'minimum': 2}}],
            )

        self.assertEqual(502, error.exception.status_code)

    async def test_plate_section_fills_generated_boundaries_and_checks_saved_hatches(self):
        from cad_coverage import check_drawing_coverage, drawing_criteria
        from cad_create_workflow import cad_workflow
        from cad_plan import normalize_plan

        plan, compiled = normalize_plan(None, {
            'views': [
                {'id': 'front', 'kind': 'front', 'origin': [0, 0]},
                {'id': 'top', 'kind': 'top', 'parent_view': 'front', 'origin': [0, 100]},
                {'id': 'cut.aa', 'kind': 'section', 'parent_view': 'front', 'origin': [140, 0],
                 'section': {'label': 'A-A', 'cutting_line': [[0, 25], [100, 25]], 'viewing_direction': 'up'}},
            ],
            'features': [
                {'id': 'body', 'kind': 'rectangular_plate', 'view': 'front', 'geometry': {'width': 100, 'height': 50}},
                {'id': 'hole', 'kind': 'hole', 'view': 'front', 'geometry': {'center': [50, 25], 'radius': 5}},
                {'id': 'slots', 'kind': 'slot_pattern', 'view': 'front',
                 'geometry': {'width': 10, 'height': 6, 'origins': [[60, 35]]}},
            ],
            'operations': [
                {'id': 'edge', 'kind': 'plate_edge_view',
                 'inputs': {'view': 'top', 'outline': 'body', 'feature_refs': ['hole']}, 'parameters': {'thickness': 10}},
                {'id': 'derived', 'kind': 'plate_section_view', 'inputs': {'view': 'cut.aa', 'source': 'edge'}},
            ],
        })
        criteria = drawing_criteria('验收：A-A 剖视图 2 个 ANSI31 填充；正视图 1 个矩形槽；正视图 圆孔 [50,25] Ø10 mm。')
        checklist, coverage_rules = check_drawing_coverage(criteria, plan, compiled)
        self.assertEqual([2, 1, '圆心 [50, 25]，孔径 Ø10（mm）'], [item['planned'] for item in checklist])
        requirements = [*compiled['requirements'], *coverage_rules]
        skipped_hatch = None
        open_slot = False
        moved_hole = False
        wrong_linetype = False
        drawing_closed = False
        catalog, layers, fills = {}, set(), []
        hidden_style = {'linetype': 'EA_HIDDEN', 'pattern': [1.5, -0.75], 'global_scale': 3}

        @asynccontextmanager
        async def service(_):
            yield object()

        def entity(kind, layer=None, vertices=None):
            handle = str(len(catalog) + 1)
            catalog[handle] = {'handle': handle, 'type': kind, 'layer': layer, 'vertices': vertices}
            return catalog[handle]

        async def tool(_, name, /, **args):
            nonlocal drawing_closed
            if name == 'drawing_new':
                drawing_closed = False
                return {'name': 'draft'}
            if name == 'drawing_save':
                Path(args['new_path']).write_bytes(b'AC1032test')
                return {'name': 'saved'}
            if name == 'drawing_close':
                drawing_closed = True
            if name == 'system_variable':
                return {'value': 4}
            if name == 'layer_create':
                layers.add(args['name'])
            if name == 'layer_list':
                return {'layers': [{'name': layer} for layer in layers]}
            if name == 'layer_apply_drawing_linetype':
                self.assertEqual(('HIDDEN', 'HIDDEN'), (args['name'], args['role']))
                return hidden_style
            if name == 'drawing_entity_catalog':
                self.assertEqual('saved', args['drawing'])
                return {'entities': [entry for handle, entry in catalog.items() if handle != skipped_hatch]}
            if name == 'entity_style':
                catalog[args['handle']]['layer'] = args['value']
            if name == 'boundary_create':
                self.assertEqual('ANSI31', args['pattern'])
                boundary, = args['handles']
                fills.append(catalog[boundary]['vertices'])
                hatch = entity('AcDbHatch')
                hatch['pattern_name'] = args['pattern']
                return {'entities': [hatch]}
            if name == 'draw_polyline':
                return entity('AcDbPolyline', args.get('layer'), args['vertices'])
            if name == 'draw_circle':
                return {**entity('AcDbCircle', args.get('layer')), 'radius': args['radius']}
            if name == 'draw_line' and args.get('layer') == 'HIDDEN':
                self.assertAlmostEqual(10 / (2 * 2.25 * 3), args['linetype_scale'])
                line = entity('AcDbLine', 'HIDDEN')
                line.update(start=args['start'], end=args['end'], scale=args['linetype_scale'])
                return line
            if name.startswith('draw_') or name == 'text_create':
                return entity(name, args.get('layer'), args.get('vertices'))
            return {}

        async def read_geometry(path, handles):
            self.assertTrue(drawing_closed)
            self.assertTrue(path.is_file())
            circle, = [handle for handle in handles if catalog[handle]['type'] == 'AcDbCircle']
            slot, = [handle for handle in handles if catalog[handle]['type'] == 'AcDbPolyline']
            self.assertEqual([60, 35], catalog[slot]['vertices'][0])
            facts = {circle: {'center': [52 if moved_hole else 50, 25], 'radius': 5}}
            if not open_slot:
                facts[slot] = {'vertices': catalog[slot]['vertices']}
            for handle in handles - {circle, slot}:
                line = catalog[handle]
                facts[handle] = {**line, 'linetype': {
                    'name': 'Continuous' if wrong_linetype else 'EA_HIDDEN', 'pattern': hidden_style['pattern'],
                    'scale': line['scale'] * hidden_style['global_scale'],
                }}
            return facts

        async def draw():
            stages = [{'title': '主体', 'entity_count': 8},
                      {'title': '剖视', 'entity_count': len(compiled['calls']) - 8}]
            with patch('cad_create_workflow.read_saved_geometry', read_geometry):
                return await cad_workflow(service, tool, self.root, compiled['calls'], '毫米', 4, None,
                                          stages=stages,
                                          call_outputs=compiled['call_outputs'], call_views=compiled['call_views'],
                                          runtime_operations=compiled['runtime_operations'], requirements=requirements)

        result = await draw()
        self.assertEqual([{'id': 'derived', 'kind': 'entity_exists', 'passed': True},
                          {'id': 'request_coverage_1', 'kind': 'request_coverage', 'passed': True, 'actual': 2},
                          {'id': 'request_coverage_2', 'kind': 'request_coverage', 'passed': True, 'actual': 1},
                          {'id': 'request_coverage_3', 'kind': 'request_coverage', 'passed': True,
                           'actual': '圆心 [50, 25]，孔径 Ø10（mm）'},
                          {'id': 'HIDDEN', 'kind': 'drawing_linetype', 'passed': True, 'actual': 'EA_HIDDEN'}],
                         result['requirements'])
        self.assertEqual([[[140, 0], [185, 0], [185, 10], [140, 10]],
                          [[195, 0], [240, 0], [240, 10], [195, 10]]], fills)
        skipped_hatch = str(len(catalog))
        catalog.clear()
        with self.assertRaisesRegex(HTTPException, '图纸验收未通过：derived'):
            await draw()
        skipped_hatch = None
        open_slot = True
        catalog.clear()
        with self.assertRaisesRegex(HTTPException, 'DWG 完整性验收未通过.*实际核对到 0 项'):
            await draw()
        open_slot = False
        moved_hole = True
        catalog.clear()
        with self.assertRaisesRegex(HTTPException, r'DWG 实测 圆心 \[52, 25\]'):
            await draw()
        moved_hole = False
        wrong_linetype = True
        catalog.clear()
        with self.assertRaisesRegex(HTTPException, '线型验收未通过.*HIDDEN'):
            await draw()

    async def test_plan_has_no_write_confirm_executes_exactly_once(self):
        service = AsyncMock()
        with patch.object(self.app, 'service', service):
            task = await self.planned()
        service.assert_not_called()
        writes = []
        async def draw(*args, artifact_id=None, phase=None, **kwargs):
            writes.append(artifact_id)
            with self.app.activity("mcp", "drawing_save"):
                current = self.store.get(self.owner, artifact_id)
                run = next(iter(current["activityRuns"].values()))
                self.assertEqual("running", run["events"][0]["status"])
            await phase('verifying')
            path = self.root / 'cad' / (artifact_id + '.dwg')
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'AC1032mock')
            return {'cadId': artifact_id, 'entities': 1, 'unit': '毫米', 'verified': True}
        request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id='A', task_id=task['id'], action='confirm')
        with patch('agent_workflows.cad_workflow', draw):
            await self.runtime.request(request)
            await self.runtime.request(request)
            await self.runtime.JOBS[task['id']]
            await self.runtime.request(request)
        self.assertEqual([task['id']], writes)
        result = self.store.get(self.owner, task['id'])
        self.assertEqual('completed', result['status'])
        run = next(iter(result["activityRuns"].values()))
        self.assertEqual("done", run["status"])
        self.assertEqual([("drawing_save", "done"), ("deliver", "done")],
                         [(event["name"], event["status"]) for event in run["events"]])
        self.assertEqual(['awaiting_confirmation', 'queued', 'executing', 'verifying', 'completed'], [event['status'] for event in result['events']])

    async def test_official_recommendation_requires_decision_and_saves_excerpt(self):
        import deepseek_search
        hit = {"url": "https://help.autodesk.com/example", "title": "CAD reference",
               "host": "help.autodesk.com", "official": True, "date": None}
        self.assertFalse(deepseek_search.official_host("autodesk.com.example.org"))
        fetch = AsyncMock(return_value={"title": "CAD reference", "content": "Technical reference. " * 20})
        with patch.object(deepseek_search, 'deepseek_tool', fetch), \
                patch.object(deepseek_search, 'RECOMMENDATIONS', self.root / 'references'), \
                patch.object(deepseek_search, 'ROOT', self.root / 'knowledge'), \
                patch.object(self.runtime, 'spawn') as spawn:
            ref = await deepseek_search.recommend_document(self.owner, hit, "Drawing units")
            task = self.store.create(self.owner, 'A', 'reference-test', 'create', {'webRecommendation': ref})
            request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id='A', task_id=task['id'], action='confirm')
            with self.assertRaises(HTTPException) as error:
                await self.runtime.request(request)
            self.assertEqual(409, error.exception.status_code)
            spawn.assert_not_called()
            saved = deepseek_search.decide_reference(self.owner, ref['id'], True)
            document = self.root / 'knowledge' / 'cad' / saved['filename']
            self.assertIn(hit['url'], document.read_text(encoding='utf-8'))
            self.assertEqual('queued', (await self.runtime.request(request))['status'])
            spawn.assert_called_once()

    async def test_failed_task_retries_once_then_requires_manual_retry(self):
        task = await self.planned()
        request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id='A', task_id=task['id'], action='confirm')
        draw = AsyncMock(side_effect=HTTPException(504, 'AutoCAD 超时'))
        with patch('agent_workflows.cad_workflow', draw):
            await self.runtime.request(request)
            await self.runtime.JOBS[task['id']]
            failed = self.store.get(self.owner, task['id'])
            self.assertEqual(('failed', 2, True), (failed['status'], failed['attempt'], failed['retryable']))
            request = request.model_copy(update={'action': 'retry', 'version': 2})
            await self.runtime.request(request)
            await self.runtime.JOBS[task['id']]
            with self.assertRaises(HTTPException):
                await self.runtime.request(request)
        self.assertEqual(3, draw.await_count)

    async def test_wps_retries_from_clean_copy_after_partial_save(self):
        source = self.root / 'source.docx'
        source.write_bytes(b'original')
        template = self.store.pin(source)
        task = self.store.create(self.owner, 'A', 'wps', 'wps', {
            'documentId': 'test', 'documentPath': str(source), 'documentDigest': template['digest'],
            'template': template, 'replacements': [{'old_text': 'old', 'new_text': 'new'}],
        })
        copies = []

        async def write(writer, tool, path, edits, phase):
            self.assertEqual(b'original', source.read_bytes())
            self.assertEqual(b'original', path.read_bytes())
            copies.append(path)
            path.write_bytes(b'edited')
            if len(copies) == 1:
                raise HTTPException(502, '保存后校验失败')
            return {'verified': True}

        request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id='A', task_id=task['id'], action='confirm')
        with patch('agent_workflows.wps_workflow', write):
            await self.runtime.request(request)
            await self.runtime.JOBS[task['id']]
        self.assertEqual(2, len(set(copies)))
        self.assertEqual(b'edited', source.read_bytes())
        self.assertEqual('completed', self.store.get(self.owner, task['id'])['status'])

    async def test_cold_start_launches_from_backend_before_waiting_for_mcp(self):
        ready = {"version": "25.1", "hwnd": 42}
        invoke = AsyncMock(side_effect=[{"state": "not_running", "executable": "C:/AutoCAD/acad.exe"}, ready, ready])
        client = object()
        with patch.object(self.app, "_autocad_process", None), \
             patch.object(self.app, "invoke_mcp", invoke), patch.object(self.app.subprocess, "Popen") as launch:
            self.assertEqual(ready, await self.app.ensure_autocad(client, 100))
            self.assertEqual(ready, await self.app.ensure_autocad(client, 100))
        launch.assert_called_once()
        self.assertEqual([{"probe": True}, {"launch": False}, {"probe": True}],
                         [call.args[-1] for call in invoke.await_args_list])

    async def test_waits_for_an_existing_autocad_process_to_register(self):
        ready = {"version": "25.1", "hwnd": 42}
        invoke = AsyncMock(side_effect=[{"state": "running_unavailable", "process_ids": [51900]}, ready])
        client = object()
        with patch.object(self.app, "invoke_mcp", invoke), patch.object(self.app.subprocess, "Popen") as launch:
            self.assertEqual(ready, await self.app.ensure_autocad(client, 100))
        launch.assert_not_called()
        invoke.assert_awaited_with(client, "acad_start", 100, {"launch": False})

    async def test_recovery_never_reexecutes_uncertain_write(self):
        task = await self.planned()
        self.store.state(task, 'executing')
        await self.runtime.recover()
        self.assertEqual('interrupted', self.store.get(self.owner, task['id'])['status'])
        self.assertFalse(self.runtime.JOBS)

    async def test_recovery_uses_verified_checkpoint(self):
        task = await self.planned()
        self.store.state(task, 'verifying')
        file = self.root / 'recovered.dwg'
        file.write_bytes(b'AC1032result')
        self.store.checkpoint(task, {'cadId': task['id']}, file)
        await self.runtime.recover()
        self.assertEqual('completed', self.store.get(self.owner, task['id'])['status'])
        self.assertFalse(self.runtime.JOBS)

    async def test_scope_change_invalidates_confirmation_and_counts_targets(self):
        originals = {'A': {'handle': 'A', 'type': 'AcDbCircle', 'radius': 10, 'center': [0, 0, 0]},
                     'B': {'handle': 'B', 'type': 'AcDbCircle', 'radius': 10, 'center': [40, 0, 0]}}
        edits = self.app.CadModification.model_validate({'source': 'drawing.dwg', 'edits': [{'handle': 'A', 'operation': 'radius', 'radius': 15}]}).edits
        rows = self.runtime.edit_rows(edits, originals)
        task = self.store.create(self.owner, 'A', 'scope', 'modify', {'source': 'drawing.dwg', 'sourcePath': 'test.dwg', 'sourceDigest': 'digest',
            'seedEdits': [edit.model_dump() for edit in edits], 'seedRows': rows, 'rows': rows, 'edits': [edit.model_dump() for edit in edits]})
        @asynccontextmanager
        async def copy(*args, **kwargs):
            yield object(), {'path': 'copy.dwg'}, None, 'digest'
        async def tool(client, name, **kwargs):
            if name == 'entity_find':
                return {'entities': [{'handle': key} for key in originals], 'next_offset': None}
            return originals[kwargs['handle']]
        request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id='A', task_id=task['id'], action='scope', scope='same_radius')
        with patch('agent_workflows.cad_source_copy', copy), patch.object(self.app, 'tool', tool):
            result = await self.runtime.request(request)
        self.assertEqual(2, result['revision'])
        self.assertEqual(2, len(result['plan']['rows']))
        with self.assertRaises(HTTPException):
            self.store.confirm(self.owner, task['id'], 1)

    async def test_block_definition_entities_cannot_be_modified_directly(self):
        edits = self.app.CadModification.model_validate({'source': 'drawing.dwg', 'edits': [{'handle': 'A', 'operation': 'radius', 'radius': 15}]}).edits
        with self.assertRaises(HTTPException):
            self.runtime.edit_rows(edits, {'A': {'type': 'AcDbCircle', 'radius': 10, 'editable_model_space': False}})

    async def test_wps_plan_pins_template_and_records_version_without_desktop_writes(self):
        template_id, document_id = uuid4(), uuid4()
        templates = self.root / 'templates'
        source = templates / str(template_id) / 'source.docx'
        source.parent.mkdir(parents=True)
        source.write_bytes(b'original-template')
        document = self.root / 'tasks' / str(document_id) / 'document.docx'
        document.parent.mkdir(parents=True)
        document.write_bytes(b'task-copy')
        metadata = document.with_name('metadata.json')
        metadata.write_text(json.dumps({'templateDigest': 'old'}), encoding='utf-8')
        async def model(query, instructions, *tools, **kwargs):
            await tools[1](replacements=[{'old_text': 'old', 'new_text': 'new', 'replace_all': True}])
            return 'planned'
        body = self.app.WordRequest(user_id=self.owner, thread_id='A', template_id=template_id,
            template_title='固定模板', task_id=document_id, instruction='replace text')
        service = AsyncMock()
        with patch.object(self.app, 'WPS_ROOT', self.root), patch.dict('os.environ', {'WPS_TEMPLATE_ROOT': str(templates)}), \
             patch('wps_document_workflow.ability', lambda fn, *_: fn), patch.object(self.app, 'run_react', model), patch.object(self.app, 'service', service):
            result = await self.app.word(body)
        service.assert_not_called()
        plan = result['engineeringTask']['plan']
        self.assertEqual('固定模板', plan['template']['name'])
        self.assertEqual(plan['template']['digest'], json.loads(metadata.read_text(encoding='utf-8'))['templateDigest'])
        self.assertEqual(b'original-template', document.read_bytes())

    async def test_document_report_uses_the_attachment_source_and_saves_only_after_confirmation(self):
        from docx import Document

        async def model(query, instructions, *tools, **kwargs):
            self.assertEqual([{"id": 1, "path": "上传/规格.xlsx", "location": "孔表"}],
                             json.loads(query)["document_sources"])
            await next(tool for tool in tools if tool.__name__ == "create_document_report")(
                output_title="安装孔核对表",
                rows=[{"item": "孔径", "finding": "Ø16 mm", "source_id": 1, "status": "明确"}],
            )
            return "planned"

        body = self.app.ChatRequest(
            user_id=self.owner, thread_id="A", workspace_path=str(self.root),
            messages=[{"role": "user", "content": "把规格附件做成 Word 核对表"}],
            workspace={"files": [{"path": "上传/规格.xlsx", "content": "[孔表]\n孔径 | Ø16 mm"}]},
        )
        with patch.object(self.app, "WPS_ROOT", self.root), patch.object(self.app, "run_react", model), \
             patch.object(self.app, "ability", lambda fn, *_: fn):
            task = (await self.app.chat(body))["engineeringTask"]
        path = Path(task["plan"]["documentPath"])
        self.assertEqual("awaiting_confirmation", task["status"])
        self.assertFalse(path.exists())

        @asynccontextmanager
        async def service(name):
            self.assertEqual("wps", name)
            yield object()

        document = Document()

        async def tool(client, tool_name, *, params):
            match params["operation"]:
                case "create":
                    return {"full_name": "Untitled"}
                case "insert":
                    document.add_paragraph(params["text"].rstrip("\r"))
                case "add":
                    table = document.add_table(rows=0, cols=4)
                    for values in params["data"]:
                        for cell, value in zip(table.add_row().cells, values):
                            cell.text = value
                case "save":
                    document.save(params["file_path"])
                    return {"full_name": params["file_path"]}
                case "export_pdf":
                    raise HTTPException(502, "No preview")
                case "close":
                    return {}
                case other:
                    self.fail(f"Unexpected WPS operation {other}")

        request = self.runtime.TaskRequest(user_id=str(self.owner), thread_id="A", task_id=task["id"], action="confirm")
        with patch.object(self.app, "service", service), patch.object(self.app, "tool", tool):
            await self.runtime.request(request)
            await self.runtime.JOBS[task["id"]]
        completed = self.store.get(self.owner, task["id"])
        self.assertEqual("completed", completed["status"])
        self.assertTrue(completed["result"]["verified"])
        self.assertEqual("上传/规格.xlsx · 孔表", Document(path).tables[0].cell(1, 2).text)


if __name__ == '__main__':
    unittest.main()
