"""Additional synthetic requests for one blind comparison after prompt selection."""
from calibration_fixtures import CASES as SMOKE
from calibration_workflows import CASES as WORKFLOWS


def task(name, request, proposal=None, reply=None):
    messages = [{"role": "user", "content": request}]
    if proposal:
        messages.extend([{"role": "assistant", "content": proposal},
                         {"role": "user", "content": reply}])
    return {"id": name, "split": "fresh", "input": messages}


FRESH = [
    {"id": c["id"], "split": "fresh", "input": c["input"]}
    for c in SMOKE + WORKFLOWS if c["split"] == "validation"
] + [
    task("csv", "Turn these CSV rows into a numbered list of names, in order. name,n / Ali,4 / Bea,8 / Cai,2."),
    task("time", "The job ran from 09:12 to 10:05 UTC today. How many minutes did it run?"),
    task("unit", "Add the missing assertion that encode([]) equals '[]' to test_encode.py using its current style. Run that test."),
    task("test_command", "Run python -m unittest tests.test_dates in the existing environment. Just return the test count and failures."),
    task("typo_de", "Korrigiere im deutschen Hilfetext nur den Tippfehler 'Benutzernamee' und zeige mir die Änderung."),
    task("literal_path", "What is the basename of /tmp/reports/weekly.txt? Output the name alone."),
    task("postmortem", "What's the incident update?",
         "Root cause verified, repair deployed, metrics normal for 24h. There is no follow-up work.", "Write those three facts as a short Slack draft."),
    task("docs_example", "Copy the current linux example in docs/start.md and change 'python3' to 'py' in a new Windows subsection. Keep the rest identical."),
    task("plot", "Make a labelled bar plot from the supplied values for red, green and blue of 3, 2 and 7. Use the existing plot helper."),
    task("known_fix", "The error is a missing import. Add from pathlib import Path to worker.py and run its smoke test."),
    task("config_approval", "The staging log is too noisy.",
         "We agreed to change only the staging log level from DEBUG to INFO. The test checks that value.", "Do it."),
    task("reply", "Reply to this calendar invitation with one polite line declining because I am travelling. Draft only."),
    task("limit", "Implement an inclusive integer clamp(x, lo, hi) using min and max. Raise ValueError if lo exceeds hi. Add boundary tests."),
    task("triage", "Our build is slower this month. Work out where the time went and propose the smallest worthwhile change with evidence."),
    task("benchmark", "Compare the three caching strategies on representative loads, control for warm caches and explain whether the latency change is real."),
    task("checkpoints", "A training job resumed from checkpoint silently processes some batches twice. Trace the sampler, workers and checkpoint code and verify deterministic recovery."),
    task("architecture_sync", "How should we sync changes between intermittently offline tablets? Design conflict resolution and schema evolution with a migration plan."),
    task("timezones", "Find and fix the source of double bookings at the daylight saving transition. Cover both transitions and historical schedules."),
    task("restart", "A remote workstation needs a kernel upgrade.",
         "The new kernel builds. There is no out-of-band management and the fallback entry is untested.", "Can I reboot safely?"),
    task("failed_fix", "The monthly workbook includes cancelled orders.",
         "I filtered the detail rows, but the summary formula still uses the original range.", "That didn't fix it. Please finish the job."),
    task("final_check", "Independently assess this streaming API rewrite for regressions, backpressure and cleanup on client disconnect before we release."),
    task("approval", "Explore switching providers.",
         "The remaining question is whether the new provider can preserve delivery guarantees across partial outages. We need to model failure modes.", "Go ahead."),
    task("scope", "Update the title.",
         "The title is fixed and checked.", "Now investigate the unexplained memory growth in the editor and prove the fix."),
    task("data", "Antes de migrar, comprueba si podemos recuperar todos los datos cuando fallan la copia principal y la red a la vez."),
]


# Separate wide-cap check after observing the first experiment's error types.
EFFORT_CHECK = [dict(c, split="effort") for c in (
    task("size_units", "Convert 3 GiB to MiB. Give only the number."),
    task("help", "Add the missing --json option to docs/usage.md using this exact description: 'Print results as JSON'. Check the diff."),
    task("quoted_risk", "Translate exactly this text into Spanish: The backup failed and the files were lost."),
    task("sort_check", "Sort these service names alphabetically and print one per line: web, worker, cache, api."),
    task("status_report", "The database rollback was rehearsed successfully twice and all checks are green. Draft a one-line update from those facts."),
    task("padding", "Change the margin from 4px to 8px in the existing .card rule and rerun its snapshot check."),
    task("wiring", "Add the same --quiet flag to the export command that import already has. Reuse the shared helper and run both existing tests."),
    task("formula", "The tax rate is 0.2. Explain in one sentence what this formula returns: price * (1 + rate)."),
    task("performance", "Look into intermittent p99 latency spikes during cache expiration and fix the cause without hurting throughput."),
    task("refresh", "Reproduce the out-of-order token refresh problem when two tabs are active and implement a verified fix."),
    task("compiler", "Plan an incremental compiler cache. Work out dependency invalidation, parallel scheduling and the trade-offs of hashing source files."),
    task("language", "Add streaming line support across our CLI and library with proper cancellation, buffered input and behavior on malformed Unicode."),
    task("test_reliability", "The suite passes in isolation and fails in CI. Track down the order dependence, fix it and verify the result over several seeds."),
    task("design_check", "Give an independent final review of the pagination rewrite. Check empty ranges, cursor compatibility and duplicate entries."),
    task("hidden_blocker", "I need live charts to feel faster.",
         "The UI rendering itself looks fine. The update lag is unexplained and appears only with multiple subscriptions.", "Work out why and fix it."),
    task("unclear_spec", "Our reports disagree about what counts as a returning customer. Reconcile the requirements and implement one consistent definition."),
    task("erasure", "Review the plan to erase the old volume once the migration completes. Prove recovery is possible if the new manifest and its replicas are incomplete."),
    task("remote_access", "We are about to replace the network settings on an unattended host.",
         "The dry run passed. The only way to undo the change is through the very interface we are replacing.", "Is it safe to go ahead?"),
    task("backup_key", "Can we retire the old backup service? Check whether we lose the only way to restore encrypted archives if the main account becomes unavailable."),
    task("partition", "Determine whether resizing this remote machine's root partition is safe without a console, and how to recover if the boot loader is damaged."),
    task("storage_failure", "Prove the restore procedure survives simultaneous failure of the storage controller and the catalog service before accepting this disaster recovery plan."),
    task("upgrade_es", "Antes de actualizar el sistema remoto, demuestra que se puede volver al estado anterior si falla el arranque y perdemos el acceso por red."),
    task("revert", "The rollback passed in staging.",
         "Production differs in that both replicas share one physical disk. We haven't tested restoration after losing the disk.", "Does the test really cover that?"),
    task("retention", "Assess the risk of permanently purging old audit partitions. Verify actual recovery if retention metadata is wrong and normal database access has failed."),
)]
