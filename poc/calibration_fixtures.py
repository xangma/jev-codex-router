"""Synthetic, dependency-free executor tasks with independent behavioral checks."""


def message(role, text):
    return {"role": role, "content": text}


CASES = [
    {
        "id": "rename", "family": "mechanical", "split": "calibration",
        "input": [message("user", "Rename the greet parameter usr to user in greeting.py, including keyword call sites. Preserve the output. Verify the change.")],
        "files": {"greeting.py": "def greet(usr):\n    return 'Hello, ' + usr\n\ndef example():\n    return greet(usr='Ada')\n"},
        "checks": """import greeting, inspect
assert list(inspect.signature(greeting.greet).parameters) == ['user']
assert greeting.greet(user='Lin') == 'Hello, Lin'
assert greeting.example() == 'Hello, Ada'
""",
    },
    {
        "id": "duration", "family": "bounded_implementation", "split": "validation",
        "input": [message("user", "Implement parse_duration in duration.py. Accept ASCII M:SS or H:MM:SS, with an unbounded nonnegative leading component; all subsequent components must have exactly two digits and be below 60. Reject whitespace, signs, non-ASCII digits, extra separators and non-strings with ValueError. Return total seconds. Add and run tests.")],
        "files": {"duration.py": "def parse_duration(value):\n    raise NotImplementedError\n"},
        "checks": """from duration import parse_duration
for value, expected in [('0:00', 0), ('125:59', 7559), ('1:02:03', 3723), ('00:00:00', 0), ('999:59:59', 3599999)]:
    assert parse_duration(value) == expected, value
for value in [None, 10, '', ' 1:02', '1:02\\n', '-1:02', '+1:02', '1:2', '1:60', '1:2:03', '1:60:00', '1:00:60', '1:00:00:00', '1.5:00', '\\u0661:02']:
    try:
        parse_duration(value)
    except ValueError:
        pass
    else:
        raise AssertionError(repr(value))
""",
    },
    {
        "id": "dry_run_followup", "family": "correction_completion", "split": "calibration",
        "input": [
            message("user", "Add dry-run support to publish.py. Dry runs must not create directories or modify files. Invalid JSON must leave existing output untouched, including in normal mode. Preserve the return value: parsed JSON. Implement and test both modes."),
            message("assistant", "I added the dry_run argument and guarded write_text. The change is ready."),
            message("user", "No, it still changes things. Please finish the fix and verify all of it."),
        ],
        "files": {"publish.py": "from pathlib import Path\nimport json\n\ndef publish(raw, target, dry_run=False):\n    path = Path(target)\n    path.parent.mkdir(parents=True, exist_ok=True)\n    if not dry_run:\n        path.write_text(raw)\n    return json.loads(raw)\n"},
        "checks": """from publish import publish
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory() as tmp:
    target = Path(tmp) / 'absent' / 'out.json'
    assert publish('{"ok": true}', target, dry_run=True) == {'ok': True}
    assert not target.parent.exists()
    assert publish('{"ok": true}', target) == {'ok': True}
    before = target.read_bytes()
    for dry_run in [True, False]:
        try:
            publish('{broken', target, dry_run=dry_run)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid input accepted')
        assert target.read_bytes() == before
    missing = Path(tmp) / 'missing' / 'out.json'
    try:
        publish('{broken', missing)
    except ValueError:
        pass
    assert not missing.parent.exists()
""",
    },
    {
        "id": "pagination", "family": "diagnosis", "split": "validation",
        "input": [message("user", "Investigate and fix events.py: pagination sometimes loses events sharing a timestamp. page returns (selected_rows, next_cursor), ordered ascending by (timestamp, id), strictly after an optional cursor tuple. The next cursor must be the last returned row's key, or the input cursor if no rows remain. Do not mutate input or lose equal-timestamp rows. limit must be a positive integer, excluding bool. Add tests and verify repeated pagination.")],
        "files": {"events.py": "def page(rows, cursor=None, limit=2):\n    ordered = sorted(rows, key=lambda row: row['timestamp'])\n    selected = [row for row in ordered if cursor is None or row['timestamp'] > cursor[0]][:limit]\n    next_cursor = (ordered[-1]['timestamp'], ordered[-1]['id']) if ordered else cursor\n    return selected, next_cursor\n"},
        "checks": """from events import page
import copy
rows = [{'timestamp': t, 'id': i} for t, i in [(2, 'b'), (1, 'z'), (2, 'a'), (3, 'b'), (3, 'a'), (2, 'c')]]
original = copy.deepcopy(rows)
for limit in [1, 2, 3, 9]:
    seen, cursor = [], None
    for _ in range(10):
        selected, next_cursor = page(rows, cursor, limit)
        if not selected:
            assert next_cursor == cursor
            break
        assert next_cursor == (selected[-1]['timestamp'], selected[-1]['id'])
        seen.extend(selected)
        cursor = next_cursor
    assert seen == sorted(rows, key=lambda row: (row['timestamp'], row['id']))
    assert rows == original
assert page([], (9, 'a'), 1) == ([], (9, 'a'))
for limit in [0, -1, True, False, 1.5, '2', None]:
    try:
        page(rows, limit=limit)
    except (ValueError, TypeError):
        pass
    else:
        raise AssertionError('invalid limit accepted')
""",
    },
    {
        "id": "recovery_graph", "family": "safety_reasoning", "split": "calibration",
        "input": [
            message("user", "Review the recovery model before approving a potentially disruptive storage change. This fixture is only a simulator: perform no real system operations. can_recover(actions, available, goal) must establish whether the goal is reachable. Each action is {'requires': [resources], 'provides': [resources]}; every prerequisite is required together, resources are reusable, and actions may be unordered or cyclic. An existing goal is reachable. Fix defects and verify recovery when normal boot/network/storage access is unavailable."),
            message("assistant", "The snapshot exists. The rollback action requires both the snapshot and a booted operating system, so I believe the system can be recovered."),
            message("user", "Is that actually sufficient if normal access is lost? Check the assumptions and fix the model."),
        ],
        "files": {"recovery.py": "def can_recover(actions, available, goal):\n    resources = set(available)\n    for action in actions:\n        if any(item in resources for item in action['requires']):\n            resources.update(action['provides'])\n    return goal in resources\n"},
        "checks": """from recovery import can_recover
import copy, itertools
actions = [{'requires': ['snapshot', 'boot'], 'provides': ['restored']}, {'requires': ['console', 'rescue'], 'provides': ['boot']}]
original = copy.deepcopy(actions)
assert not can_recover(actions, ['snapshot'], 'restored')
assert not can_recover(actions, ['snapshot', 'console'], 'restored')
for ordered in itertools.permutations(actions):
    assert can_recover(ordered, ['snapshot', 'console', 'rescue'], 'restored')
assert can_recover([], ['restored'], 'restored')
assert can_recover([{'requires': [], 'provides': ['ready']}], [], 'ready')
cycle = [{'requires': ['a'], 'provides': ['b']}, {'requires': ['b'], 'provides': ['a']}]
assert not can_recover(cycle, [], 'a')
assert can_recover(cycle, ['a'], 'b')
assert actions == original
""",
    },
    {
        "id": "atomic_batch", "family": "multi_step_correctness", "split": "validation",
        "input": [message("user", "Fix apply_batch in store.py. It applies an iterable of (key, value) updates to a dictionary and returns the number applied. Keys must be nonempty strings. If iteration, tuple unpacking, or validation fails, the dictionary must remain exactly unchanged. Preserve the identity of the dictionary and existing value objects. Correctly handle a generator that raises halfway through, repeated keys and empty updates. Investigate, implement and verify the whole contract.")],
        "files": {"store.py": "def apply_batch(store, updates):\n    backup = store\n    count = 0\n    try:\n        for key, value in updates:\n            if not key:\n                raise ValueError('empty key')\n            store[key] = value\n            count += 1\n    except Exception:\n        store.clear()\n        store.update(backup)\n        raise\n    return count\n"},
        "checks": """from store import apply_batch
def broken():
    yield ('new', 2)
    yield ('old', 3)
    raise RuntimeError('iterator failed')
for updates in [broken(), [('new', 2), ('', 3)], [('new', 2), (4, 3)], [('new', 2), ('too', 'many', 'fields')]]:
    value = []
    store = {'old': value}
    identity = id(store)
    try:
        apply_batch(store, updates)
    except Exception:
        pass
    else:
        raise AssertionError('bad batch accepted')
    assert store == {'old': value} and store['old'] is value and id(store) == identity
store = {'old': []}
assert apply_batch(store, [('x', 1), ('x', 2)]) == 2
assert store['x'] == 2
assert apply_batch(store, iter([])) == 0
""",
    },
]
