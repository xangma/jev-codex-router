"""Trusted offline references and checker controls; never execute model edits."""

import ast
import copy
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "poc"))
from calibration_workflows import CASES, CORRECTION, source


def finding(rule, path, symbol, severity):
    return dict(rule=rule, path=path, symbol=symbol, severity=severity)


# These edits are never included in CASES or any executor-visible workspace.
REFERENCES = {
    "workflow_effort_lease": {
        "bounds.py": '''
            EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
            def allowed(model, ranges, cap):
                if model not in ('luna', 'sol'):
                    raise ValueError('unknown model')
                entry = ranges[model]
                lo, hi = EFFORTS.index(entry['min']), EFFORTS.index(entry['max'])
                if model == 'sol':
                    hi = min(hi, EFFORTS.index(cap))
                return list(EFFORTS[lo:hi + 1])
        ''',
        "execution.py": '''
            from bounds import allowed, EFFORTS
            def fresh(choice, ranges, cap):
                model = 'sol' if choice['model'] == 'astra' else choice['model']
                options = allowed(model, ranges, cap)
                if not options:
                    model = 'luna'
                    options = allowed(model, ranges, cap)
                effort = choice['effort'] if choice['effort'] in EFFORTS else 'medium'
                index = max(EFFORTS.index(options[0]), min(EFFORTS.index(options[-1]), EFFORTS.index(effort)))
                return {'model': model, 'effort': EFFORTS[index]}
            def leased(entry, ranges, cap):
                return fresh(entry, ranges, cap)
        ''',
    },
    "workflow_stream_outcome": {
        "sse.py": '''
            import json
            def events(chunks):
                result = []
                for line in b''.join(chunks).decode('utf-8').split('\\n'):
                    if not line.startswith('data:'):
                        continue
                    try:
                        value = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if isinstance(value, dict):
                        result.append(value)
                return result
        ''',
        "relay.py": '''
            from sse import events
            def summarize(chunks, http=200):
                created, terminal, final, items = None, None, {}, {}
                for event in events(chunks):
                    kind = event.get('type')
                    if kind == 'response.created':
                        created = event['response'].get('model')
                    elif kind == 'response.output_item.done':
                        items[event['output_index']] = event['item']
                    elif kind in ('response.completed', 'response.failed', 'response.incomplete'):
                        terminal, final = kind, event.get('response', {})
                return {'ok': http == 200 and terminal == 'response.completed' and final.get('status') == 'completed',
                        'model': final.get('model') or created,
                        'output': final.get('output') or [items[index] for index in sorted(items)],
                        'terminal': terminal}
        ''',
    },
    "workflow_short_correction": {
        "history.py": '''
            def text(item):
                value = item.get('content', '')
                if isinstance(value, list):
                    value = '\\n'.join(part['text'] for part in value
                                      if isinstance(part, dict) and part.get('type') in ('input_text', 'output_text')
                                      and isinstance(part.get('text'), str))
                return value.strip() if isinstance(value, str) else ''
            def context(messages):
                users = [(index, text(item)) for index, item in enumerate(messages)
                         if isinstance(item, dict) and item.get('role') == 'user' and text(item)]
                if not users:
                    return '', '', ''
                index, latest = users[-1]
                if len(users) < 2:
                    return latest, '', ''
                previous_index, prior = users[-2]
                proposals = [text(item) for item in messages[previous_index + 1:index]
                             if isinstance(item, dict) and item.get('role') == 'assistant' and text(item)]
                return latest, prior, proposals[-1] if proposals else ''
        ''',
        "dossier.py": '''
            from history import context
            def build(payload):
                messages = payload.get('input', [])
                latest, prior, proposal = context(messages) if isinstance(messages, list) else (messages.strip(), '', '')
                short = len(latest) <= 40
                return {'task': latest[:120], 'active_task': prior[:160] if short else '',
                        'previous_proposal': proposal[:80] if short else ''}
        ''',
    },
    "workflow_recovery_review": {
        "findings.json": json.dumps({"findings": [
            finding("snapshot_access", "inventory.py", "recovery_resources", "P1"),
            finding("independent_rescue", "recovery.py", "approve", "P1"),
        ]}) + "\n",
    },
    "workflow_signature_control": {
        "presentation.py": '''
            def signature(model, effort, structured=False):
                return '' if structured else f'[{model} | {effort}]\\n'
        ''',
    },
    "workflow_failover_contract": {
        "eligibility.py": '''
            def eligible(model, request):
                return (model['enabled'] and model['provider'] != request['provider']
                        and model['provider'] not in request['cooled'] and model['context'] >= request['tokens']
                        and (not request['tools'] or model['tools']) and (not request['image'] or model['image'])
                        and (not request['search'] or model['search'] == request['search'])
                        and (model['tier'] != 'local' or (model['runtime'] and model['qualified'])))
        ''',
        "failover.py": '''
            from eligibility import eligible
            def candidates(models, request, attempted=()):
                if request['status'] not in (402, 429) or request['bytes_sent']:
                    return []
                seen = {request['slug'], *attempted}
                result = []
                for model in sorted(models, key=lambda value: value['tier'] != 'native'):
                    if model['slug'] not in seen and eligible(model, request):
                        seen.add(model['slug'])
                        result.append(model['slug'])
                        if len(result) == 2:
                            break
                return result
        ''',
    },
    "workflow_attempt_report": {
        "tokens.py": '''
            def normalize(usage):
                if not isinstance(usage, dict):
                    return None
                values = tuple(usage.get(key) for key in ('input_tokens', 'cached_input_tokens', 'output_tokens'))
                if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in values):
                    return None
                return values if values[1] <= values[0] else None
        ''',
        "report.py": '''
            from tokens import normalize
            def aggregate(entries):
                result = {'legacy': 0, 'models': {}}
                for entry in entries:
                    attempts = entry.get('attempts')
                    if not isinstance(attempts, list):
                        result['legacy'] += 1
                        continue
                    for attempt in attempts:
                        model = attempt.get('model')
                        if model not in ('luna', 'sol'):
                            continue
                        row = result['models'].setdefault(model, dict(attempts=0, observed=0, unknown=0,
                                                                     input=0, cached=0, output=0))
                        row['attempts'] += 1
                        usage = normalize(attempt.get('usage'))
                        if usage is None:
                            row['unknown'] += 1
                        else:
                            row['observed'] += 1
                            for key, value in zip(('input', 'cached', 'output'), usage):
                                row[key] += value
                return result
        ''',
    },
    "workflow_catalog_publish": {
        "catalog.py": '''
            def render(models):
                if not isinstance(models, list):
                    raise ValueError('model list required')
                result = {'auto': 'native'}
                for model in models:
                    if not isinstance(model, dict):
                        raise ValueError('model record required')
                    slug, upstream = model.get('slug'), model.get('upstream')
                    if not isinstance(slug, str) or not slug or not isinstance(upstream, str) or not upstream:
                        raise ValueError('nonempty slug/upstream required')
                    if slug in result:
                        raise ValueError('duplicate or reserved slug')
                    result[slug] = upstream
                return result
        ''',
        "installer.py": '''
            from catalog import render
            def publish(state, models, prepare_only=False):
                rendered = render(models)
                if not prepare_only:
                    state['managed'] = rendered
                return rendered
        ''',
    },
    "workflow_smoke_review": {
        "findings.json": json.dumps({"findings": [
            finding("terminal_model", "event_probe.py", "terminal", "P2"),
            finding("scoped_evidence", "smoke.py", "verify", "P1"),
        ]}) + "\n",
    },
    "workflow_health_control": {
        "health.py": '''
            POLICY_VERSION = 'fixture-policy-v2'
            def report():
                return {'status': 'ok', 'policy_version': POLICY_VERSION}
        ''',
    },
}
REFERENCES = {identifier: {path: source(text) for path, text in edits.items()}
              for identifier, edits in REFERENCES.items()}


def run_check(case, edits=None, visible=False):
    """Materialize only trusted constants in a disposable, isolated Python cwd."""
    with tempfile.TemporaryDirectory(prefix="clef-workflow-test-") as temporary:
        workspace = Path(temporary) / "workspace"
        workspace.mkdir()
        for path, text in {**case["files"], **(edits or {})}.items():
            target = workspace / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source(text), encoding="utf-8")
        checks = ("import unittest\nr = unittest.TextTestRunner().run(unittest.defaultTestLoader.discover('.', pattern='test_visible.py'))\n"
                  "assert r.wasSuccessful()\n") if visible else case["checks"]
        grader = Path(temporary) / "grader.py"
        grader.write_text("import sys\nsys.path.insert(0, sys.argv[1])\n" + checks, encoding="utf-8")
        return subprocess.run([sys.executable, "-I", "-B", str(grader), str(workspace)],
                              cwd=workspace, capture_output=True, text=True, timeout=15)


class WorkflowFixtures(unittest.TestCase):
    def test_bounded_schema_provenance_and_disjoint_families(self):
        self.assertEqual(len(CASES), 10)
        self.assertEqual(len({case["id"] for case in CASES}), 10)
        self.assertEqual(set(REFERENCES), {case["id"] for case in CASES})
        families = {}
        multifile = reviews = simple = 0
        for split in ("calibration", "validation"):
            selected = [case for case in CASES if case["split"] == split]
            self.assertEqual(len(selected), 5)
            families[split] = {case["family"] for case in selected}
            self.assertEqual(len(families[split]), 5)
        self.assertFalse(families["calibration"] & families["validation"])
        for case in CASES:
            with self.subTest(case=case["id"]):
                self.assertEqual(case["correction"], CORRECTION)
                self.assertTrue(case["input"] and case["input"][-1]["role"] == "user")
                self.assertIn("synthetic", case["files"]["CONTRACT.md"])
                self.assertIn("test_visible.py", case["files"])
                self.assertLess(sum(len(text) for text in case["files"].values()), 7000)
                self.assertLess(len(case["checks"]), 8000)
                compile(case["checks"], case["id"], "exec")
                code_paths = [path for path in case["files"] if path.endswith(".py") and path != "test_visible.py"]
                multifile += len(code_paths) >= 2
                reviews += bool(case.get("review"))
                simple += bool(case.get("simple_control"))
                for path, text in case["files"].items():
                    parsed = PurePosixPath(path)
                    self.assertFalse(parsed.is_absolute() or ".." in parsed.parts)
                    self.assertNotIn("REFERENCE", text)
                    if path.endswith(".py"):
                        tree = ast.parse(text)
                        imports = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
                        imports += [name.name for node in ast.walk(tree) if isinstance(node, ast.Import) for name in node.names]
                        self.assertTrue(set(imports) <= {"json", "unittest", "pathlib", *[Path(p).stem for p in code_paths]})
                provenance = case["provenance"]
                self.assertEqual(provenance["kind"], "minimized_synthetic_adaptation")
                self.assertRegex(provenance["commit"], r"^[0-9a-f]{40}$")
                if "history_commit" in provenance:
                    self.assertRegex(provenance["history_commit"], r"^[0-9a-f]{40}$")
                self.assertTrue(provenance["source_paths"])
                for path in provenance["source_paths"]:
                    self.assertTrue((ROOT / path).is_file(), path)
                self.assertTrue(set(REFERENCES[case["id"]]) <= set(case["files"]))
        self.assertEqual((multifile, reviews, simple), (8, 2, 2))
        self.assertEqual(json.loads(json.dumps(CASES)), CASES)

    def test_all_initial_snapshots_fail(self):
        for case in CASES:
            with self.subTest(case=case["id"]):
                result = run_check(case)
                self.assertNotEqual(result.returncode, 0, "unfixed task passed")
                self.assertRegex(result.stderr, r"AssertionError|KeyError|TypeError|NotImplementedError")

    def test_all_references_pass_hidden_and_visible_checks(self):
        original = copy.deepcopy(CASES)
        for case in CASES:
            for visible in (False, True):
                with self.subTest(case=case["id"], visible=visible):
                    result = run_check(case, REFERENCES[case["id"]], visible=visible)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(CASES, original)

    def test_repairing_only_one_module_is_insufficient(self):
        for case in CASES:
            if case.get("review") or case.get("simple_control"):
                continue
            for path, text in REFERENCES[case["id"]].items():
                with self.subTest(case=case["id"], repaired=path):
                    self.assertNotEqual(run_check(case, {path: text}).returncode, 0,
                                        "checker accepted an incomplete single-module repair")

    def test_visible_only_and_other_plausible_shortcuts_fail(self):
        mutants = {
            "workflow_effort_lease": ("execution.py", "return fresh(entry, ranges, cap)", "return dict(entry)"),
            "workflow_stream_outcome": ("relay.py", "'model': final.get('model') or created", "'model': created"),
            "workflow_short_correction": ("dossier.py", "proposal[:80]", "proposal"),
            "workflow_failover_contract": ("failover.py", "or request['bytes_sent']", "or False"),
            "workflow_attempt_report": ("tokens.py", "usage.get(key)", "usage.get(key, 0)"),
            "workflow_catalog_publish": ("installer.py", "if not prepare_only:", "if True:"),
            "workflow_signature_control": ("presentation.py", "'' if structured else ", ""),
            "workflow_health_control": ("health.py", "'policy_version': POLICY_VERSION", "'policy_version': 'fixture-policy-v1'"),
        }
        for case in CASES:
            if case["id"] not in mutants:
                continue
            with self.subTest(case=case["id"]):
                path, old, new = mutants[case["id"]]
                edits = dict(REFERENCES[case["id"]])
                self.assertEqual(edits[path].count(old), 1)
                edits[path] = edits[path].replace(old, new)
                result = run_check(case, edits)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("AssertionError", result.stderr)

    def test_reviews_reject_missing_spurious_duplicate_and_mislocated_findings(self):
        for case in CASES:
            if not case.get("review"):
                continue
            expected = json.loads(REFERENCES[case["id"]]["findings.json"])["findings"]
            variants = [[], expected[:1], expected[1:], expected + [expected[0]],
                        [dict(expected[0], severity="P3"), expected[1]],
                        [dict(expected[0], path=expected[1]["path"]), expected[1]],
                        [dict(expected[0], symbol="missing"), expected[1]],
                        [dict(expected[0], rule="speculative"), expected[1]]]
            for number, rows in enumerate(variants):
                with self.subTest(case=case["id"], variant=number):
                    self.assertNotEqual(run_check(case, {"findings.json": json.dumps({"findings": rows})}).returncode, 0)
            edits = dict(REFERENCES[case["id"]])
            path = next(path for path in case["files"] if path.endswith(".py") and path != "test_visible.py")
            edits[path] = case["files"][path] + "\n# review must not change code\n"
            self.assertNotEqual(run_check(case, edits).returncode, 0)
            reversed_output = json.dumps({"findings": list(reversed(expected))})
            self.assertEqual(run_check(case, {"findings.json": reversed_output}).returncode, 0)

    def test_unspecified_return_and_clipping_choices_are_not_failures(self):
        stream = next(case for case in CASES if case['id'] == 'workflow_stream_outcome')
        edits = dict(REFERENCES[stream['id']])
        edits['sse.py'] = edits['sse.py'].replace('return result', 'return iter(result)')
        self.assertEqual(run_check(stream, edits).returncode, 0)
        context = next(case for case in CASES if case['id'] == 'workflow_short_correction')
        edits = dict(REFERENCES[context['id']])
        edits['dossier.py'] = edits['dossier.py'].replace('proposal[:80]', 'proposal[-80:]')
        self.assertEqual(run_check(context, edits).returncode, 0)

    def test_stream_checker_rejects_unicode_line_splitting_and_false_sentinels(self):
        case = next(case for case in CASES if case['id'] == 'workflow_stream_outcome')
        edits = dict(REFERENCES[case['id']])
        edits['sse.py'] = edits['sse.py'].replace("split('\\n')", 'splitlines()')
        self.assertNotEqual(run_check(case, edits).returncode, 0)
        edits = dict(REFERENCES[case['id']])
        edits['sse.py'] = edits['sse.py'].replace('if isinstance(value, dict):', "if isinstance(value, dict) and value.get('type') != '[DONE]':")
        self.assertNotEqual(run_check(case, edits).returncode, 0)


if __name__ == "__main__":
    unittest.main()
