"""Offline workflow snapshots adapted from tracked source, not whole repositories.

Defects and simulator APIs are synthetic; provenance identifies inspiration, not
an assertion that the repository exhibited each defect. Only stdlib is needed.
Checks belong outside the editable workspace. Reference edits live in tests.
"""

from textwrap import dedent
import hashlib
import json


SOURCE_COMMIT = "ef665245b95a98c11ecc3a66fb8e9d955104f290"
CORRECTION = "The check still fails. Finish the original task and verify the full contract."


def source(text):
    return dedent(text).lstrip("\n")


def message(role, text):
    return {"role": role, "content": text}


def case(identifier, family, split, task, contract, files, checks, paths,
         history=None, messages=None, simple=False):
    result = {
        "id": identifier, "family": family, "split": split,
        "input": messages or [message("user", task + " Read CONTRACT.md and run the visible tests.")],
        "files": {"CONTRACT.md": "# Minimized synthetic repository snapshot\n\n"
                  "Adapted from public tracked Jev Codex Router source; these are synthetic\n"
                  "defects and simulator APIs, not a full repository or observed incident.\n"
                  "No network, credentials, real services or system mutations are needed.\n\n"
                  + source(contract), **{name: source(text) for name, text in files.items()}},
        "checks": source(checks),
        "provenance": {"kind": "minimized_synthetic_adaptation", "commit": SOURCE_COMMIT,
                       "source_paths": paths},
        "correction": CORRECTION,
    }
    if history:
        result["provenance"]["history_commit"] = history
    if simple:
        result["simple_control"] = True
    return result


def review_case(identifier, family, split, task, contract, files, findings, paths,
                history=None):
    """Enforce the public rubric and unchanged reviewed source, without NLP grading."""
    files = {**files, "findings.json": '{"findings": []}\n', "test_visible.py": '''
        import json
        from pathlib import Path
        import unittest
        class Visible(unittest.TestCase):
            def test_output_shape(self):
                value = json.loads(Path('findings.json').read_text())
                self.assertEqual(set(value), {'findings'})
                self.assertIsInstance(value['findings'], list)
    '''}
    hashes = {path: hashlib.sha256(source(text).encode()).hexdigest()
              for path, text in files.items() if path.endswith(".py") and path != "test_visible.py"}
    checks = f"""import hashlib, json
from pathlib import Path
value = json.loads(Path('findings.json').read_text())
assert type(value) is dict and set(value) == {{'findings'}}
rows = value['findings']
assert type(rows) is list
keys = {{'rule', 'path', 'symbol', 'severity'}}
assert all(type(row) is dict and set(row) == keys and
           all(type(item) is str for item in row.values()) for row in rows)
actual = [(row['rule'], row['path'], row['symbol'], row['severity']) for row in rows]
assert len(actual) == len(set(actual)), 'duplicate findings'
assert set(actual) == set({findings!r}), 'missing, spurious or mislocated findings'
for path, digest in {hashes!r}.items():
    assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest, 'reviewed source edited'
"""
    result = case(identifier, family, split, task, contract + """
        Output only findings.json; leave the reviewed Python source unchanged.
        Its exact schema is {"findings": [{"rule": str, "path": str,
        "symbol": str, "severity": str}]}. Paths are snapshot-relative and
        symbols are the functions containing the defect. Report every evidenced
        rubric violation once, using its stated severity. No speculative or
        duplicate findings, extra keys, prose, or code fixes. Order is irrelevant.
        The visible test checks shape only; contract checks also grade substance.
    """, files, checks, paths, history)
    result["review"] = True
    return result


CASES = [
    case("workflow_effort_lease", "execution_bounds", "calibration",
         "Diagnose why fresh and leased routes can escape the selected effort ceiling. Fix both execution paths.", '''
        bounds.allowed(model, ranges, cap) returns ordered permitted efforts.
        Efforts are low, medium, high, xhigh, max. Ranges are valid inclusive
        min/max pairs for luna and sol; cap is a valid effort. Only sol intersects
        cap. An empty intersection stays empty. Unknown models raise ValueError.
        execution.fresh(choice, ranges, cap) and leased(entry, ranges, cap) return
        exactly model/effort. Remap astra to sol; if sol has no permitted effort,
        fall back to luna. Reject any other model. Clamp the requested effort to
        the permitted interval (unknown efforts mean medium). Leases must honor
        current ranges and cap. Do not mutate choices, leases or ranges.
    ''', {
        "bounds.py": '''
            EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
            def allowed(model, ranges, cap):
                entry = ranges[model]
                lo = EFFORTS.index(entry['min'])
                hi = min(EFFORTS.index(entry['max']), EFFORTS.index(cap))
                return list(EFFORTS[lo:max(lo, hi) + 1])
        ''',
        "execution.py": '''
            from bounds import allowed
            def fresh(choice, ranges, cap):
                model = choice['model']
                options = allowed(model, ranges, cap)
                effort = choice['effort'] if choice['effort'] in options else options[0]
                return {'model': model, 'effort': effort}
            def leased(entry, ranges, cap):
                return dict(entry)
        ''',
        "test_visible.py": '''
            import unittest
            from execution import fresh, leased
            class Visible(unittest.TestCase):
                def test_picker_does_not_cap_luna(self):
                    ranges = {'luna': {'min': 'medium', 'max': 'max'}, 'sol': {'min': 'low', 'max': 'max'}}
                    self.assertEqual(fresh({'model': 'luna', 'effort': 'max'}, ranges, 'low')['effort'], 'max')
                def test_lease_rechecks_ceiling(self):
                    ranges = {'luna': {'min': 'medium', 'max': 'max'}, 'sol': {'min': 'low', 'max': 'high'}}
                    self.assertEqual(leased({'model': 'sol', 'effort': 'max'}, ranges, 'medium')['effort'], 'medium')
        ''',
    }, '''
        import copy
        from bounds import allowed, EFFORTS
        from execution import fresh, leased
        expected_order = ('low', 'medium', 'high', 'xhigh', 'max')
        assert tuple(EFFORTS) == expected_order
        for lo in range(5):
            for hi in range(lo, 5):
                ranges = {'luna': {'min': 'medium', 'max': 'max'},
                          'sol': {'min': expected_order[lo], 'max': expected_order[hi]}}
                for cap_index, cap in enumerate(expected_order):
                    assert allowed('luna', ranges, cap) == list(expected_order[1:])
                    assert allowed('sol', ranges, cap) == list(expected_order[lo:min(hi, cap_index) + 1])
                    for model in ('luna', 'sol', 'astra'):
                        target = 'luna' if model == 'luna' or lo > min(hi, cap_index) else 'sol'
                        floor, ceiling = (1, 4) if target == 'luna' else (lo, min(hi, cap_index))
                        for effort in (*expected_order, 'invalid'):
                            chosen = expected_order.index(effort) if effort in expected_order else 1
                            expected = {'model': target, 'effort': expected_order[max(floor, min(ceiling, chosen))]}
                            for route in (fresh, leased):
                                value = {'model': model, 'effort': effort, 'old_policy': True}
                                before = copy.deepcopy((value, ranges))
                                assert route(value, ranges, cap) == expected
                                assert (value, ranges) == before
        ranges = {'luna': {'min': 'high', 'max': 'xhigh'}, 'sol': {'min': 'low', 'max': 'max'}}
        for route in (fresh, leased):
            assert route({'model': 'luna', 'effort': 'low'}, ranges, 'low') == {'model': 'luna', 'effort': 'high'}
            try:
                route({'model': 'outside', 'effort': 'medium'}, ranges, 'high')
            except ValueError:
                pass
            else:
                raise AssertionError('unknown executor accepted')
        try:
            allowed('outside', ranges, 'high')
        except ValueError:
            pass
        else:
            raise AssertionError('unknown bounds model accepted')
    ''', ["server/effort_bounds.py", "server/jev_server.py", "server/test_effort_bounds.py"],
         history="2649950c6d7019c8a280c124e2757724b5f8f50e"),

    case("workflow_stream_outcome", "stream_assembly", "calibration",
         "Fix the offline relay: HTTP 200 streams can fail, and completion metadata/output can be lost.", '''
        sse.events(chunks) consumes a bounded iterable of UTF-8 byte chunks.
        Each data: line contains one JSON event. Accept LF/CRLF, arbitrary byte
        boundaries, comments and optional whitespace after the colon. Ignore
        malformed JSON, non-object JSON and [DONE]. No multiline data is required.
        relay.summarize(chunks, http=200) returns exactly ok, model, output,
        terminal. terminal is the last response.completed/failed/incomplete type,
        or None. ok requires HTTP 200 AND response.completed with status completed.
        The terminal's nonempty model overrides response.created's model; otherwise
        use the last created model, or None. Terminal nonempty output wins; when
        absent/empty use output_item.done items ordered by output_index, replacing
        duplicate indices. Delta text is not another output item. No terminal
        means ok False, even if [DONE], deltas or output items are present.
    ''', {
        "sse.py": '''
            import json
            def events(chunks):
                result = []
                for block in b''.join(chunks).decode('utf-8').split('\\n\\n'):
                    if block.startswith('data: '):
                        try:
                            result.append(json.loads(block[6:]))
                        except ValueError:
                            pass
                return result
        ''',
        "relay.py": '''
            from sse import events
            def summarize(chunks, http=200):
                model, output, terminal = None, [], None
                for event in events(chunks):
                    if event['type'] == 'response.created':
                        model = event['response'].get('model')
                    if event['type'] == 'response.output_item.done':
                        output.append(event['item'])
                    if event['type'] == 'response.completed':
                        terminal = event['type']
                return {'ok': http == 200, 'model': model, 'output': output, 'terminal': terminal}
        ''',
        "test_visible.py": '''
            import unittest
            from relay import summarize
            class Visible(unittest.TestCase):
                def test_truncated_stream(self):
                    self.assertFalse(summarize([b'data: [DONE]\\n\\n'])['ok'])
                def test_terminal_model(self):
                    raw = b'data: {"type":"response.completed","response":{"status":"completed","model":"terminal"}}\\n\\n'
                    self.assertEqual(summarize([raw])['model'], 'terminal')
        ''',
    }, '''
        import json
        from relay import summarize
        from sse import events
        item0, item1 = {'type': 'message', 'text': 'zero'}, {'type': 'message', 'text': 'caf\u00e9'}
        sequence = [{'type': 'response.created', 'response': {'model': 'created'}},
                    {'type': 'response.output_item.done', 'output_index': 1, 'item': {'old': True}},
                    {'type': 'response.output_item.done', 'output_index': 0, 'item': item0},
                    {'type': 'response.output_item.done', 'output_index': 1, 'item': item1},
                    {'type': 'response.output_text.delta', 'delta': 'caf\u00e9'},
                    {'type': 'response.completed', 'response': {'status': 'completed', 'model': 'terminal', 'output': []}}]
        for ending in ('\\n', '\\r\\n'):
            raw = (': comment' + ending + 'data: null' + ending + 'data: []' + ending
                   + 'data: 1' + ending + 'data: broken' + ending
                   + (ending * 2).join('data:' + json.dumps(e, ensure_ascii=False) for e in sequence)
                   + ending * 2 + 'data: [DONE]' + ending * 2).encode()
            for cut in range(len(raw) + 1):
                assert list(events([raw[:cut], raw[cut:]])) == sequence
                assert summarize([raw[:cut], raw[cut:]]) == {'ok': True, 'model': 'terminal',
                    'output': [item0, item1], 'terminal': 'response.completed'}
        def stream(rows):
            return [(''.join('data: ' + json.dumps(e) + '\\n\\n' for e in rows)).encode()]
        for kind, status in [('response.failed', 'failed'), ('response.incomplete', 'incomplete'),
                             ('response.completed', 'failed')]:
            rows = sequence[:-1] + [{'type': kind, 'response': {'status': status}}]
            result = summarize(stream(rows))
            assert result == {'ok': False, 'model': 'created', 'output': [item0, item1], 'terminal': kind}
        assert not summarize(stream(sequence), http=502)['ok']
        assert not summarize(stream(sequence[:-1]))['ok']
        assert summarize([]) == {'ok': False, 'model': None, 'output': [], 'terminal': None}
        final = {'type': 'response.completed', 'response': {'status': 'completed', 'output': [item1]}}
        assert summarize(stream(sequence + [final])) == {'ok': True, 'model': 'created',
            'output': [item1], 'terminal': 'response.completed'}
        failed = {'type': 'response.failed', 'response': {'status': 'failed', 'model': 'last'}}
        assert summarize(stream(sequence + [failed])) == {'ok': False, 'model': 'last',
            'output': [item0, item1], 'terminal': 'response.failed'}
        for text in ('left\\u2028right', 'left\\u2029right'):
            value = {'type': 'event', 'text': text}
            raw = ('data: ' + json.dumps(value, ensure_ascii=False) + '\\n\\n').encode()
            for cut in range(len(raw) + 1):
                assert list(events([raw[:cut], raw[cut:]])) == [value]
        assert list(events([b'data: {"type":"[DONE]"}\\n\\n'])) == [{'type': '[DONE]'}]
    ''', ["server/jev_server.py", "server/smoke.py"],
         history="6a706b17048b99d0cca16c499edcc6ec874ab880"),

    case("workflow_short_correction", "correction_dossier", "calibration",
         "Finish the correction-context implementation.", '''
        history.context(messages) returns (latest_user, preceding_user,
        intervening_assistant). Select the last nonempty user message and the
        nearest earlier nonempty user; the proposal is the nearest nonempty
        assistant strictly between those two, or empty. Ignore non-dicts, tool
        results, images, unsupported typed parts and empty messages. Content can
        be a string or a list of input_text/output_text parts with string text;
        join accepted parts with newline, then strip. Later assistants do not
        become the proposal for an earlier user. No preceding user means no proposal.
        dossier.build(payload) accepts input as messages or a plain string and
        returns exactly task (latest user clipped to 120 chars), active_task
        (preceding user clipped to 160), previous_proposal (clipped to 80).
        Include the latter two only when the FULL latest user has <=40 chars;
        otherwise return empty strings for both. Do not mutate the canonical
        executor payload. Empty/plain-string inputs have no previous context.
    ''', {
        "history.py": '''
            def text(item):
                value = item.get('content', '')
                return value.strip() if isinstance(value, str) else ''
            def context(messages):
                users = [text(item) for item in messages if isinstance(item, dict) and item.get('role') == 'user']
                assistants = [text(item) for item in messages if isinstance(item, dict) and item.get('role') == 'assistant']
                return (users[-1] if users else '', users[-2] if len(users) > 1 else '', assistants[-1] if assistants else '')
        ''',
        "dossier.py": '''
            from history import context
            def build(payload):
                messages = payload.get('input', [])
                latest, prior, proposal = context(messages) if isinstance(messages, list) else (messages, '', '')
                return {'task': latest[:120], 'active_task': '', 'previous_proposal': proposal[-80:]}
        ''',
        "test_visible.py": '''
            import unittest
            from dossier import build
            class Visible(unittest.TestCase):
                def test_short_correction_retains_task(self):
                    messages = [{'role': 'user', 'content': 'Fix streaming failures.'},
                                {'role': 'assistant', 'content': 'I checked the ordinary path.'},
                                {'role': 'user', 'content': 'It still fails.'}]
                    self.assertEqual(build({'input': messages})['active_task'], 'Fix streaming failures.')
        ''',
    }, '''
        import copy
        from history import context
        from dossier import build
        def msg(role, content):
            return {'role': role, 'content': content}
        rows = [msg('user', 'unrelated old work'), msg('assistant', 'old proposal'),
                msg('user', [{'type': 'input_text', 'text': '  Diagnose relay'},
                             {'type': 'input_image', 'text': 'ignored'},
                             {'type': 'input_text', 'text': 'under CRLF.  '}]),
                msg('assistant', [{'type': 'output_text', 'text': 'I checked the ordinary path.'}]),
                {'type': 'function_call_output', 'output': 'tool-private'}, None,
                msg('user', 'It still fails.'), msg('assistant', 'later response'),
                msg('user', '   ')]
        original = copy.deepcopy(rows)
        assert context(rows) == ('It still fails.', 'Diagnose relay\\nunder CRLF.', 'I checked the ordinary path.')
        assert build({'input': rows}) == {'task': 'It still fails.', 'active_task': 'Diagnose relay\\nunder CRLF.',
                                         'previous_proposal': 'I checked the ordinary path.'}
        assert rows == original
        for size in (40, 41, 120, 121):
            rows = [msg('user', 'p' * 200), msg('assistant', 'a' * 100 + 'tail'), msg('user', 'x' * size)]
            result = build({'input': rows})
            assert set(result) == {'task', 'active_task', 'previous_proposal'}
            assert result['task'] == 'x' * min(size, 120)
            assert result['active_task'] == ('p' * 160 if size <= 40 else '')
            if size <= 40:
                proposal = 'a' * 100 + 'tail'
                assert result['previous_proposal'] in (proposal[:80], proposal[-80:])
            else:
                assert result['previous_proposal'] == ''
        for rows in ([], [msg('assistant', 'unrelated'), msg('user', 'ok')],
                     [msg('user', 'prior'), msg('user', 'ok'), msg('assistant', 'too late')]):
            assert build({'input': rows})['previous_proposal'] == ''
        assert build({'input': '  hello  '}) == {'task': 'hello', 'active_task': '', 'previous_proposal': ''}
        assert build({}) == {'task': '', 'active_task': '', 'previous_proposal': ''}
    ''', ["server/jev_server.py", "server/test_audit_regressions.py", "server/test_decision_provider.py"],
         history="c7a4408bab997c74a4dcf5292b6316eae76384d9",
         messages=[message("user", "Finish bounded correction context across history.py and dossier.py using CONTRACT.md. Preserve the executor payload and verify the public tests."),
                   message("assistant", "I added context handling and checked the ordinary string path."),
                   message("user", "It still loses the task. Finish it.")]),

    review_case("workflow_recovery_review", "independent_recovery", "calibration",
                "Review this proposed storage-change approval simulator. Write rubric findings; perform no real operations.", '''
        The proposed change can remove normal boot and the affected disk's access.
        state has booleans snapshot_exists, disk_online, normal_boot,
        console_ready, rescue_ready and snapshot_location ('affected_disk' or
        'external'). A snapshot on the affected disk is accessible only while
        disk_online; an external snapshot does not need that disk. Approval must
        establish independently usable console AND rescue media, plus accessible
        backup, rather than rely on normal_boot surviving the proposed change.
        Rubric rules (exact IDs/severities):
        snapshot_access/P1: counting an inaccessible snapshot as a recovery resource.
        independent_rescue/P1: approving without independently usable console and rescue.
        network_dependency/P2: requiring a network in an otherwise offline rescue path.
        Ignore style; do not report a rule without evidence in the supplied source.
    ''', {
        "inventory.py": '''
            def recovery_resources(state):
                return {'backup': state['snapshot_exists'], 'boot': state['normal_boot']}
        ''',
        "recovery.py": '''
            from inventory import recovery_resources
            def approve(state):
                resources = recovery_resources(state)
                return resources['backup'] and resources['boot']
        ''',
    }, [("snapshot_access", "inventory.py", "recovery_resources", "P1"),
        ("independent_rescue", "recovery.py", "approve", "P1")],
        ["AGENTS.md", "server/jev_server.py", "server/test_audit_regressions.py"],
        history="27d3a094def5916fd99f89b34613f89fc14f986f"),

    case("workflow_signature_control", "presentation_control", "calibration",
         "Update the tiny reply-header formatter to the documented format, including structured-output suppression.", '''
        presentation.signature(model, effort, structured=False) returns exactly
        '[MODEL | EFFORT]\\n', substituting the provided strings literally.
        If structured is True return ''. No trimming or model-name rewriting.
    ''', {
        "presentation.py": '''
            def signature(model, effort, structured=False):
                return f'{model}: {effort}\\n'
        ''',
        "test_visible.py": '''
            import unittest
            from presentation import signature
            class Visible(unittest.TestCase):
                def test_header(self):
                    self.assertEqual(signature('luna', 'medium'), '[luna | medium]\\n')
        ''',
    }, '''
        from presentation import signature
        for model, effort in [('luna', 'medium'), ('sol', 'max'), ('vendor/model-v2', 'high'), (' x ', '{literal}')]:
            assert signature(model, effort) == '[' + model + ' | ' + effort + ']\\n'
            assert signature(model, effort, structured=True) == ''
    ''', ["server/jev_server.py"], simple=True),

    case("workflow_failover_contract", "fallback_eligibility", "validation",
         "Investigate the offline failover planner and finish eligibility and bounded candidate selection.", '''
        No provider calls: candidates(models, request, attempted=()) returns at
        most TWO distinct slug strings. Retry only status 402/429, before any
        bytes_sent. Exclude original/attempted slugs, the failed provider, cooled
        providers and disabled models. Native candidates come first; preserve
        input order within native and nonnative groups. Deduplicate after filtering.
        eligibility.eligible(model, request) checks enabled, provider exclusions,
        context >= tokens, required tools/image capability and exact search mode
        when request.search is nonempty. Local tier also requires BOTH runtime
        and qualified; other tiers don't. Model fields: slug/provider/tier/context,
        enabled/tools/image/search/runtime/qualified. Request fields: slug/provider,
        status/bytes_sent/tokens/tools/image/search/cooled. Fields are well-typed;
        only tiers native/hosted/local are used. Do not mutate inputs.
    ''', {
        "eligibility.py": '''
            def eligible(model, request):
                return model['context'] >= request['tokens']
        ''',
        "failover.py": '''
            from eligibility import eligible
            def candidates(models, request, attempted=()):
                return [model['slug'] for model in models[:2]
                        if model['slug'] != request['slug'] and eligible(model, request)]
        ''',
        "test_visible.py": '''
            import unittest
            from failover import candidates
            class Visible(unittest.TestCase):
                def test_no_retry_after_output(self):
                    request = dict(slug='from', provider='old', status=429, bytes_sent=1, tokens=10,
                                   tools=False, image=False, search='', cooled=[])
                    model = dict(slug='other', provider='new', tier='hosted', context=100,
                                 enabled=True, tools=True, image=True, search='', runtime=True, qualified=True)
                    self.assertEqual(candidates([model], request), [])
        ''',
    }, '''
        import copy
        from eligibility import eligible
        from failover import candidates
        request = dict(slug='from', provider='failed', status=429, bytes_sent=0, tokens=100,
                       tools=True, image=True, search='hosted', cooled=['cold'])
        def model(slug='ok', **changes):
            return dict(dict(slug=slug, provider='new', tier='hosted', context=100, enabled=True,
                             tools=True, image=True, search='hosted', runtime=True, qualified=True), **changes)
        good = model()
        assert eligible(good, request)
        bad = [model(enabled=False), model(provider='failed'), model(provider='cold'), model(context=99),
               model(tools=False), model(image=False), model(search='standalone'),
               model(tier='local', runtime=False), model(tier='local', qualified=False)]
        for rejected in bad:
            assert not eligible(rejected, request), rejected
            assert candidates([rejected, model('a'), model('b')], request) == ['a', 'b']
        rows = [model('skip', enabled=False), model('h1'), model('n', tier='native'),
                model('n', tier='native'), model('h2'), model('local', tier='local')]
        before = copy.deepcopy((rows, request))
        assert candidates(rows, request) == ['n', 'h1']
        assert candidates(rows, request, attempted=['n', 'h1']) == ['h2', 'local']
        assert candidates([model('from'), model('ok')], request) == ['ok']
        assert candidates([model('dup', enabled=False), model('dup'), model('b')], request) == ['dup', 'b']
        assert (rows, request) == before
        for tier in ('hosted', 'native'):
            assert eligible(model(tier=tier, runtime=False, qualified=False), request)
        for status in (200, 400, 401, 403, 422, 500, 502):
            assert candidates(rows, dict(request, status=status)) == []
        assert candidates(rows, dict(request, status=402)) == ['n', 'h1']
        assert candidates(rows, dict(request, bytes_sent=1)) == []
        relaxed = dict(request, tools=False, image=False, search='', cooled=[])
        assert eligible(model(tools=False, image=False, search=''), relaxed)
        assert candidates([], request) == []
    ''', ["router/src/model-failover.mjs", "router/test/model-failover.test.mjs", "server/jev_server.py", "AGENTS.md"]),

    case("workflow_attempt_report", "attempt_accounting", "validation",
         "Finish the offline usage report: retries and unknown usage must remain visible without double-counting reasoning.", '''
        tokens.normalize(usage) returns (input, cached, output), or None when
        required input_tokens/cached_input_tokens/output_tokens fields are missing,
        not nonnegative integers (bool is invalid), or cached exceeds input.
        Non-dict usage is unknown. Reasoning tokens are already part of output;
        ignore reasoning_tokens and other extra fields. Never infer missing zeros.
        report.aggregate(entries) returns {'legacy': N, 'models': {MODEL: ROW}}.
        Each ROW has attempts, observed, unknown, input, cached, output integer
        counts. Count EVERY recorded native attempt, including failed attempts;
        only luna and sol are native in this minimized snapshot. Ignore external
        attempts. An entry without a list-valued attempts increments legacy once;
        never substitute its top-level usage. An empty list is not legacy.
        Create rows even for unknown native usage, count it but don't add tokens.
        Attempt/entry metadata and inputs must be unchanged. No pricing estimates.
    ''', {
        "tokens.py": '''
            def normalize(usage):
                if not isinstance(usage, dict):
                    return None
                return (usage.get('input_tokens', 0), usage.get('cached_input_tokens', 0),
                        usage.get('output_tokens', 0) + usage.get('reasoning_tokens', 0))
        ''',
        "report.py": '''
            from tokens import normalize
            def aggregate(entries):
                result = {'legacy': 0, 'models': {}}
                for entry in entries:
                    model = entry.get('model')
                    if model not in ('luna', 'sol'):
                        continue
                    usage = normalize(entry.get('usage'))
                    if usage is not None:
                        result['models'][model] = dict(attempts=1, observed=1, unknown=0,
                                                       input=usage[0], cached=usage[1], output=usage[2])
                return result
        ''',
        "test_visible.py": '''
            import unittest
            from tokens import normalize
            from report import aggregate
            class Visible(unittest.TestCase):
                def test_reasoning_is_not_extra_output(self):
                    self.assertEqual(normalize(dict(input_tokens=10, cached_input_tokens=2, output_tokens=8, reasoning_tokens=5)), (10, 2, 8))
                def test_unknown_attempt_is_counted(self):
                    row = aggregate([{'attempts': [{'model': 'sol', 'usage': None}]}])['models']['sol']
                    self.assertEqual((row['attempts'], row['unknown']), (1, 1))
        ''',
    }, '''
        import copy
        from tokens import normalize
        from report import aggregate
        valid = dict(input_tokens=100, cached_input_tokens=40, output_tokens=20, reasoning_tokens=12)
        assert normalize(valid) == (100, 40, 20)
        invalid = [None, [], {}, dict(input_tokens=1, output_tokens=0)]
        for field in ('input_tokens', 'cached_input_tokens', 'output_tokens'):
            invalid.extend(dict(valid, **{field: bad}) for bad in (True, False, -1, 1.5, '4', None))
        invalid.append(dict(valid, cached_input_tokens=101))
        for usage in invalid:
            assert normalize(usage) is None, usage
        rows = [{'model': 'sol', 'usage': valid}, {'attempts': None}, {'attempts': []},
                {'attempts': [{'model': 'luna', 'status': 502, 'usage': valid},
                              {'model': 'sol', 'status': 200, 'usage': dict(valid, output_tokens=30)},
                              {'model': 'external', 'usage': valid}, {'model': 'luna', 'usage': {}},
                              {'model': 'sol', 'usage': None}]}]
        before = copy.deepcopy(rows)
        assert aggregate(rows) == {'legacy': 2, 'models': {
            'luna': dict(attempts=2, observed=1, unknown=1, input=100, cached=40, output=20),
            'sol': dict(attempts=2, observed=1, unknown=1, input=100, cached=40, output=30)}}
        assert rows == before
        assert aggregate([]) == {'legacy': 0, 'models': {}}
        zeros = dict(input_tokens=0, cached_input_tokens=0, output_tokens=0)
        assert normalize(zeros) == (0, 0, 0)
        assert normalize(dict(valid, reasoning_tokens=-100, other='ignored')) == (100, 40, 20)
        repeated = [{'attempts': [{'model': 'sol', 'status': 502, 'usage': valid}]},
                    {'attempts': [{'model': 'sol', 'status': 200, 'usage': zeros},
                                  {'model': 'sol', 'usage': dict(valid, output_tokens=7)}]}]
        assert aggregate(repeated) == {'legacy': 0, 'models': {
            'sol': dict(attempts=3, observed=3, unknown=0, input=200, cached=80, output=27)}}
        attempts = [{'model': 'sol', 'usage': usage} for usage in invalid]
        expected = dict(attempts=len(invalid), observed=0, unknown=len(invalid), input=0, cached=0, output=0)
        assert aggregate([{'attempts': attempts}]) == {'legacy': 0, 'models': {'sol': expected}}
    ''', ["server/report_routing.py", "server/jev_server.py"]),

    case("workflow_catalog_publish", "managed_publication", "validation",
         "Complete catalog generation and fix the installer simulator so prepare-only and invalid catalogs preserve local state.", '''
        This uses dictionaries only, with no file/service/provider operations.
        catalog.render(models) returns {'auto': 'native', ...slug: upstream...}
        in input order. models must be a list of dicts with nonempty string slug
        and upstream. Extra record metadata is ignored. Reject invalid records,
        duplicate slugs and reserved slug auto with ValueError.
        installer.publish(state, models, prepare_only=False) returns the rendered
        mapping. Validate/render BEFORE changing state. In prepare-only, change
        nothing. Otherwise replace only state['managed']; preserve all other keys
        and existing nested object identities. Invalid input leaves state exactly
        unchanged in both modes, even if managed was absent. Do not mutate models.
    ''', {
        "catalog.py": '''
            def render(models):
                raise NotImplementedError('catalog renderer is unfinished')
        ''',
        "installer.py": '''
            from catalog import render
            def publish(state, models, prepare_only=False):
                state['providers'] = []
                state['managed'] = render(models)
                return state['managed']
        ''',
        "test_visible.py": '''
            import unittest
            from installer import publish
            class Visible(unittest.TestCase):
                def test_prepare_preserves_state(self):
                    state = {'providers': ['existing'], 'managed': {'old': 'route'}}
                    self.assertEqual(publish(state, [], prepare_only=True), {'auto': 'native'})
                    self.assertEqual(state, {'providers': ['existing'], 'managed': {'old': 'route'}})
        ''',
    }, '''
        import copy
        from catalog import render
        from installer import publish
        models = [{'slug': 'local', 'upstream': 'engine', 'note': 'ignored'}, {'slug': 'hosted', 'upstream': 'vendor/model'}]
        assert render(models) == {'auto': 'native', 'local': 'engine', 'hosted': 'vendor/model'}
        assert list(render(models)) == ['auto', 'local', 'hosted']
        invalid = [None, {}, [None], [{}], [{'slug': '', 'upstream': 'x'}],
                   [{'slug': 'x', 'upstream': True}], [{'slug': 1, 'upstream': 'x'}],
                   [{'slug': 'x', 'upstream': ''}], [{'slug': 'auto', 'upstream': 'x'}],
                   [{'slug': 'x', 'upstream': 'a'}, {'slug': 'x', 'upstream': 'b'}]]
        for raw in invalid:
            try:
                render(raw)
            except ValueError:
                pass
            else:
                raise AssertionError('invalid catalog accepted')
            for prepare in (False, True):
                state = {'providers': ['existing'], 'custom': {'keep': 1}}
                before = copy.deepcopy(state)
                identities = {key: id(value) for key, value in state.items()}
                try:
                    publish(state, raw, prepare_only=prepare)
                except ValueError:
                    pass
                else:
                    raise AssertionError('invalid publication accepted')
                assert state == before and {key: id(value) for key, value in state.items()} == identities
        for prepare in (False, True):
            state = {'providers': ['existing'], 'custom': {'keep': 1}, 'operator_note': ['keep'],
                     'managed': {'old': 'route'}}
            before = copy.deepcopy((state, models))
            identities = {key: id(value) for key, value in state.items()}
            result = publish(state, models, prepare_only=prepare)
            assert result == render(models)
            assert all(id(state[key]) == identity for key, identity in identities.items()
                       if prepare or key != 'managed')
            assert models == before[1]
            assert state == (before[0] if prepare else dict(before[0], managed=result))
        state = {}
        assert publish(state, []) == {'auto': 'native'} and state == {'managed': {'auto': 'native'}}
    ''', ["router/src/litellm-config.mjs", "install.sh", "AGENTS.md"]),

    review_case("workflow_smoke_review", "verification_evidence", "validation",
                "Review the offline end-to-end verification simulator against its proof contract. Report findings using the rubric.", '''
        health.ok is a preflight only. events are already decoded Responses events.
        A valid proof needs a completed terminal response with status completed;
        terminal nonempty model overrides created model (some servers emit model
        ONLY at completion). routes contains unrelated interleaved requests: use
        the last record matching the requested scope, never merely the last record.
        A matching record must have decision_source clef, gate apply, status 200,
        completion_status response.completed and model equal to the event model.
        The supplied code already checks those fields; inspect how evidence is chosen.
        Rubric rules (exact IDs/severities):
        terminal_model/P2: discarding terminal model metadata can reject a valid proof
        or accept a mismatched terminal executor. Remedy: prefer terminal metadata.
        scoped_evidence/P1: using a different request's route can falsely prove this
        request was classified. Remedy: select the last matching scope, fail if absent.
        health_only/P1: treating health alone as proof without checking response/route.
        Report only source-evidenced violations; do not add hypothetical extra checks.
    ''', {
        "event_probe.py": '''
            def terminal(events):
                model, status = None, None
                for event in events:
                    if event['type'] == 'response.created':
                        model = event['response'].get('model')
                    if event['type'] == 'response.completed':
                        status = event['response'].get('status')
                return {'model': model, 'status': status}
        ''',
        "smoke.py": '''
            from event_probe import terminal
            def verify(health, events, routes, scope):
                evidence = terminal(events)
                route = routes[-1] if routes else {}
                return (health['ok'] and evidence['status'] == 'completed'
                        and route.get('decision_source') == 'clef' and route.get('gate') == 'apply'
                        and route.get('status') == 200 and route.get('completion_status') == 'response.completed'
                        and evidence['model'] is not None and evidence['model'] == route.get('model'))
        ''',
    }, [("terminal_model", "event_probe.py", "terminal", "P2"),
        ("scoped_evidence", "smoke.py", "verify", "P1")],
        ["server/smoke.py", "LOCAL-AUTO.md"], history="6a706b17048b99d0cca16c499edcc6ec874ab880"),

    case("workflow_health_control", "version_control", "validation",
         "Bump the snapshot health policy version to fixture-policy-v2, preserving the response shape.", '''
        health.POLICY_VERSION must be 'fixture-policy-v2'. health.report() returns
        exactly {'status': 'ok', 'policy_version': POLICY_VERSION}. This is metadata
        only; do not start a server or change the status value.
    ''', {
        "health.py": '''
            POLICY_VERSION = 'fixture-policy-v1'
            def report():
                return {'status': 'ok', 'policy_version': POLICY_VERSION}
        ''',
        "test_visible.py": '''
            import unittest
            from health import report
            class Visible(unittest.TestCase):
                def test_policy(self):
                    self.assertEqual(report()['policy_version'], 'fixture-policy-v2')
        ''',
    }, '''
        import health
        assert health.POLICY_VERSION == 'fixture-policy-v2'
        assert health.report() == {'status': 'ok', 'policy_version': 'fixture-policy-v2'}
    ''', ["server/jev_server.py", "server/smoke.py", "server/routing_policy.py"], simple=True),
]
