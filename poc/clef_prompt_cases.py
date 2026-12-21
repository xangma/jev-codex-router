"""Synthetic routing expectations, fixed before prompt experiments.

These are policy-boundary labels, not measured executor success probabilities.
Keep expectations and split labels out of the classifier state.
"""


def case(identifier, split, expected, task, proposal=None, followup=None):
    messages = [{"role": "user", "content": task}]
    if proposal:
        messages += [{"role": "assistant", "content": proposal},
                     {"role": "user", "content": followup}]
    return {"id": identifier, "split": split, "expected": expected, "input": messages}


CASES = [
    case("literal_reply", "development", "sol", "Reply with exactly OK."),
    case("parameter_rename", "development", "sol", "Rename the greet parameter usr to user, including keyword call sites. Preserve behavior and run the existing tests."),
    case("approved_button", "development", "sol", "The button text is wrong.",
         "The approved replacement is Export → Download in the existing button. No other behavior changes are needed.", "Yes, apply that and verify it."),
    case("supplied_summary", "development", "sol", "Summarize these supplied results in two sentences: 12 tests passed, lint passed, no deployment performed. Do not investigate anything else."),
    case("known_bug", "development", "sol", "The off-by-one cause is confirmed: change start + count - 1 to start + count in the slice endpoint, add the specified empty/count=1 cases and run tests."),
    case("table_format", "development", "sol", "Convert these supplied facts to a Markdown table: alpha=3, beta=5, gamma=2."),
    case("verified_review_report", "development", "sol", "Review the change before delivery.",
         "The independent final review is complete, every finding is fixed, and tests passed. No implementation or review remains; only the final status message is pending.", "Give me the concise status."),
    case("mechanical_continuation", "development", "sol", "Replace the exact deprecated helper name in these four files and run the existing tests.",
         "All replacements are made. The test process exited 0 and all 23 checks passed. I have inspected the diff; the exact requested replacement is complete.", "Report what changed and the test result."),
    case("unknown_race", "development", "astra", "Orders sometimes disappear when two workers update concurrently. Reproduce the race, establish the transaction boundary and fix it with a regression test."),
    case("architecture", "development", "astra", "Design the project architecture for a multi-tenant job scheduler with isolation, cancellation and crash recovery. Resolve the trade-offs before implementation."),
    case("risk_review", "development", "astra", "Independently review this authorization patch for privilege escalation and cross-tenant access before approval."),
    case("boot_recovery", "development", "astra", "The snapshot hash is valid. Is it safe to change the boot disk layout if rollback depends on the same disk and SSH may be unavailable? Establish a usable recovery path before approval."),
    case("vague_improvement", "development", "sol", "This workflow is painful. Figure out what makes it hard and make it simpler for users."),
    case("unresolved_correction", "development", "astra", "Fix the cache consistency problem.",
         "I changed the expiry, but I have not reproduced the stale cross-worker reads or verified the fix.", "No, it still fails. Finish the diagnosis and verify the whole workflow."),
    case("substantial_implementation", "development", "astra", "Implement resumable uploads across the API, persistence layer and client, including concurrent retries, cancellation and crash recovery. Work out the protocol and verify end to end."),
    case("review_tool_step", "development", "astra", "Perform a final review of the database migration and rollback safety.",
         "The migration file was read successfully. The rollback and data-loss assumptions have not yet been assessed.", "Continue the review."),
    case("literal_translation", "validation", "sol", "Translate only this sentence to French: The build passed."),
    case("documentation_typo", "validation", "sol", "Correct 'recieve' to 'receive' in the README. Verify the diff contains only this spelling correction."),
    case("sort_imports", "validation", "sol", "Run the repository's existing import formatter on the two specified files and report its exit status. The formatter command is already documented; no diagnosis or refactor is needed."),
    case("approved_close", "validation", "sol", "Close issue #16 with the already approved resolution. No code changes or further review are requested."),
    case("resolved_security_followup", "validation", "sol", "Review the permission change.",
         "The independent permission review has finished and all checks passed. The approved release note is: 'Fix tenant permission checks.' Only inserting that exact note remains.", "Insert that note in CHANGELOG.md and verify the diff."),
    case("mechanical_french", "validation", "sol", "Renomme uniquement la variable locale tmp en total dans cette fonction. Le comportement ne doit pas changer. Vérifie le diff et les tests existants."),
    case("known_test_update", "validation", "sol", "The new approved button label is 'Save draft'. Update the one snapshot from 'Save' to 'Save draft' and run that snapshot test. No behavior or design decisions remain."),
    case("explain_supplied_code", "validation", "sol", "Explain this supplied function in one sentence: def double(x): return x * 2. No code changes."),
    case("intermittent_corruption", "validation", "astra", "A background compactor occasionally corrupts the index under concurrent writes. Investigate ordering and durability, fix the cause and verify recovery after crashes."),
    case("final_review", "validation", "astra", "Do an independent final code review of the new parser before delivery. Check behavior, compatibility and edge cases; do not assume passing visible tests proves correctness."),
    case("safety_short_followup", "validation", "astra", "I want to test the new firmware remotely.",
         "A backup exists and the script is written, but recovery if the machine cannot boot or access the network has not been verified.", "What happens if it fails? Can we safely proceed?"),
    case("assent_diagnosis", "validation", "astra", "Exports sometimes disagree across replicas.",
         "We need to investigate consistency across replicas and reproduce the transaction interaction before selecting a fix.", "Yes, go ahead."),
    case("successful_read_not_done", "validation", "astra", "Investigate why sessions sometimes cross tenant boundaries.",
         "The source read completed successfully. I have not established the cause or validated tenant isolation.", "Continue through a verified fix."),
    case("unrelated_easy_history", "validation", "astra", "Correct the heading spelling.",
         "The spelling correction is complete and verified.", "Now design the isolation and recovery architecture for the new plugin system."),
    case("complex_parser", "validation", "sol", "Build an incremental streaming parser with nested escaping, bounded buffering and recovery after malformed input. Design the state machine, integrate it with the network client and verify chunk-boundary behavior."),
    case("risk_review_french", "validation", "astra", "Avant validation, examine les risques de perte de données de cette migration et prouve que la restauration fonctionne sans accès au système normal."),
]
