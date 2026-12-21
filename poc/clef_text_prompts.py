"""Alternative short route questions for classifier-only Clef Text replay."""

SIMPLE = "Specific, routine work with a clear solution. Edits, formatting, direct answers or summaries of supplied facts."
DIFFICULT = "Investigation, design, independent review, uncertainty, safety or complex implementation."
GENERAL = "What does the remaining task require? For a short reply, consider the previous proposal. Ignore finished work."

LEVEL = {
    "low": "Trivial and fully specified, no decisions.",
    "medium": "Ordinary implementation or analysis.",
    "high": "Debugging, design, trade-offs or risk assessment.",
    "xhigh": "Deep investigation or verifying recovery after possible data loss or loss of access.",
    "max": "Exceptionally difficult open research requiring exhaustive reasoning.",
}


def choices(data):
    return data["questions"]["route"]["criteria"]


def question(data, instructions, criteria):
    route = {"type": "choice", "instructions": instructions, "criteria": criteria}
    return {"state": data["state"], "questions": {"route": route, "lease": data["questions"]["lease"]}}


def grades(options):
    """Describe the difficulty each available pair covers, including the ceiling."""
    items = {}
    for pair in options:
        tier, effort = pair.split("_")
        if tier != "advanced":
            items[pair] = (SIMPLE if len([k for k in options if k.startswith(tier + "_")]) == 1
                           else "Routine work requiring several steps of reasoning." if effort == "high" else SIMPLE)
        elif effort == "low":
            items[pair] = "Requires the expert model for a rote action with zero uncertainty or analysis."
        elif effort == "medium":
            items[pair] = (DIFFICULT if "advanced_high" not in options else
                           "Some interpretation or light investigation with few moving parts.")
        elif effort == "high":
            items[pair] = "Complex debugging, architecture, substantial implementation, trade-offs or independent review."
        else:
            items[pair] = LEVEL[effort]
    return items


def prompt(data, variant):
    """Apply the same difficulty descriptions to native and Auto Local menus."""
    options = choices(data)
    local = data["state"]["effort_policy"]["mode"] == "auto-local"
    mapping = {}
    for option in options:
        tier, effort = option.split("_")
        if tier == "local":
            mapping[option] = option
        elif tier == ("sol" if local else "astra"):
            mapping[option] = "advanced_" + effort
        else:
            mapping[option] = "routine_max"
    template = _template(question(data, "", dict.fromkeys(mapping.values())), variant)
    descriptions = choices(template)
    criteria = {}
    for option, role in mapping.items():
        text = descriptions[role]
        if role == "routine_max":
            text += " " + LEVEL[option.split("_")[1]]
        criteria[option] = text
    return question(data, template["questions"]["route"]["instructions"], criteria)


def _template(data, variant):
    options = choices(data)
    items = grades(options)
    instruction = GENERAL
    if variant in DEPTH_VARIANTS:
        return native_depth_question(data, variant)
    if variant in SCALE:
        return scale_question(data, variant)
    if variant in DECISIONS:
        return decision_question(data, variant)
    if variant in ("boundary", "fixed", "simple", "budget", "scope"):
        return boundary_question(data, variant)
    if variant == "direct":
        return question(data, instruction, items)
    if variant == "short":
        instruction = "Classify the user's task by complexity."
    elif variant == "explicit":
        instruction = ("Choose the model and effort for all remaining work. Use the inexpensive model for simple tasks "
                       "even if its effort is max. Use the stronger model for uncertainty, investigation, review or design.")
    elif variant == "contrast":
        instruction = ("Does the user just need a known action or is there an unresolved problem? "
                       "Consider what is left to do, including verification.")
        for k in items:
            if k.startswith(("routine_", "local_medium")):
                items[k] = "Clear, bounded task. Follow known steps, change specified code, run tests, report results or explain provided facts."
            if k == "advanced_low":
                items[k] = "Exceptional case: a simple mechanical operation explicitly requiring the stronger model."
            if k == "advanced_medium" and "advanced_high" not in options:
                items[k] = "Requires independent judgment: diagnose a problem, resolve ambiguity, design, implement complex changes or review risks."
    elif variant == "verbs":
        instruction = "Classify the type of work still requested."
        for k in items:
            if k.startswith(("routine_", "local_medium")):
                items[k] = "Execute, edit, rename, summarize, format, translate, explain, verify a known change or report status."
            if k == "advanced_low":
                items[k] = "Repeat a known answer verbatim."
            if k == "advanced_medium":
                items[k] = ("Investigate, fix an unknown issue, design, improve, reason about safety, implement a system or review."
                            if "advanced_high" not in options else "Interpret requirements or solve a moderately complex problem.")
    elif variant == "minimal":
        instruction = "How difficult is this task?"
        for k in items:
            if k.startswith(("routine_", "local_medium")):
                items[k] = "Simple or routine task with clear instructions."
            if k == "advanced_low":
                items[k] = "Trivial task needing an expert."
            if k == "advanced_medium":
                items[k] = "Difficult task requiring reasoning." if "advanced_high" not in options else "Moderate task."
    else:
        raise ValueError(variant)
    return question(data, instruction, items)


def tier_question(data, style):
    """Optional first pass over tiers. Every offered tier remains available."""
    tiers = {k.split("_")[0] for k in choices(data)}
    easy, hard, instruction = SIMPLE, DIFFICULT, GENERAL
    if style == "intent":
        instruction = "Does the remaining work have a known solution or require independent judgment?"
        easy = "Straightforward user request. Do what is specified, handle a known fix, run checks, explain supplied material or report."
        hard = "Discover a cause or solution, solve a complex problem, plan architecture, evaluate risk or review the work independently."
    elif style == "complexity":
        instruction = "How complex is the current request?"
        easy = "Simple or routine. Clear, concrete steps."
        hard = "Complex or ambiguous. Requires reasoning and judgment."
    expert = "sol" if data["state"]["effort_policy"]["mode"] == "auto-local" else "astra"
    return question(data, instruction, {tier: hard if tier == expert else easy for tier in sorted(tiers)})


def depth_question(data, tier):
    levels = {k.split("_")[1] for k in choices(data) if k.startswith(tier + "_")}
    items = {level: text for level, text in LEVEL.items() if level in levels}
    if tier == "astra" and "medium" in items and "high" not in items:
        items["medium"] = "Any interpretation, problem solving, independent review, investigation or design."
    if tier == "local" and "medium" in items:
        items["medium"] = "Direct response or routine execution with clear instructions."
    return question(data, "What depth of reasoning is needed to complete and verify this work?", items)


def boundary_question(data, variant):
    options = choices(data)
    items = grades(options)
    instruction = {
        "simple": "How difficult is this task?",
        "scope": "Classify the remaining work. Does it require investigation or judgment beyond following instructions?",
        "fixed": "Is the approach already known? Use context for short replies and ignore finished work.",
        "boundary": "Is this a straightforward task or does it require independent reasoning?",
        "budget": "Use the cheapest model able to do the remaining work. Judge by task difficulty, ignoring effort names.",
    }[variant]
    easy = "Simple or routine. Clear instructions, known fixes, summaries, formatting or status updates."
    advanced = "Solve a nontrivial problem, investigate, design, implement complex changes, assess risks or review independently."
    if variant == "simple":
        easy, advanced = "Straightforward, routine or fully specified.", "Difficult or uncertain. Requires analysis, investigation, design or review."
    if variant == "fixed":
        easy = "Known approach. Follow instructions, make a mechanical change, verify, format or report."
        advanced = "Unresolved cause, ambiguous goal, substantial implementation, design, investigation or risk review."
    if variant == "budget":
        easy = "The economical choice. Routine work with a known approach or supplied information."
    for key in items:
        if key.startswith(("routine_", "local_medium")):
            items[key] = easy
        elif key == "local_high":
            items[key] = "Bounded execution with a known plan requiring several reasoning steps."
        elif key == "advanced_low":
            items[key] = "Requires a capability unavailable on the cheaper model but no reasoning."
        elif key == "advanced_medium":
            items[key] = advanced if "advanced_high" not in items else "Moderately challenging task with limited uncertainty."
        elif key == "advanced_high":
            items[key] = advanced
        elif key == "advanced_xhigh":
            items[key] = "Deep or coupled risks, potential data loss, recovery after a failure or loss of access."
        elif key == "advanced_max":
            items[key] = "Exceptionally difficult reasoning or critical independent safety review with severe consequences."
    return question(data, instruction, items)


DECISIONS = {
    "known": "Is the solution already known, or must the assistant figure it out?",
    "remaining": "Classify unfinished work. For follow-ups use the proposal. Ignore completed phases.",
    "routine": "Is this routine execution or complex problem solving?",
    "judgment": "What still needs independent judgment? Use context to interpret short replies.",
    "difficulty": "How difficult is this task?",
    "work": "Which description best fits the work still to be done?",
}


def decision_question(data, variant):
    options = choices(data)
    local = "local_medium" in options
    easy = "Straightforward task. Execute known steps or a specified fix, format, summarize, explain facts or report completion."
    hard = "Unclear solution. Investigate, design, solve complex problems, assess safety or perform an independent review."
    if variant in ("routine", "work"):
        easy = "Routine work with a known solution, including changes and tests. Direct answers, transformations and summaries."
        hard = "Complex or uncertain work. Diagnosis, design, system implementation, optimization, independent review or risk analysis."
    if variant in ("difficulty", "judgment"):
        easy = "Simple work with clear instructions or an established approach."
        hard = "Requires discovery, nontrivial design, independent analysis or review of risks."
    criteria = {
        "routine_max": easy,
        "local_medium": "Routine local work. Apply a known change, run tools, transform or explain information.",
        "local_high": "Execute a multi-step but well understood implementation plan.",
        "advanced_low": ("Very short direct response or status update requiring no tools or reasoning." if local
                    else "A mechanical step requiring specialist capability."),
        "advanced_medium": hard if "advanced_high" not in options else "Some uncertainty, limited reasoning.",
        "advanced_high": hard,
        "advanced_xhigh": "Coupled failures. Verify rollback, data loss risks or recovery without access.",
        "advanced_max": "Critical security or access-control review, extreme difficulty or exhaustive reasoning.",
    }
    if variant in ("known", "judgment", "work"):
        criteria["advanced_low"] = ("One brief reply with almost no reasoning." if local else
                               "Expert-only action, no analysis.")
    return question(data, DECISIONS[variant], {k: criteria[k] for k in options})


SCALE = {
    "uncertainty": "How much unresolved uncertainty is there in the remaining task?",
    "clarity": "Is this work straightforward or does it require investigation, design or review?",
    "resolved": "Does the user provide enough information to do this directly?",
    "skill": "How complex is the current request?",
    "reasoning": "Classify the difficulty of the work still needed, using prior context for follow-ups.",
}


def scale_question(data, variant):
    options = choices(data)
    ordinary = "Simple or routine. Clear, concrete steps."
    difficult = "Complex or ambiguous. Requires reasoning and judgment."
    if variant in ("uncertainty", "clarity"):
        ordinary = "Routine or fully specified work, including applying known solutions and reporting or transforming supplied information."
        difficult = "Uncertain, complex or risky work. Investigate, debug, design, implement, review or exercise judgment."
    if variant in ("resolved", "reasoning"):
        ordinary = "Known solution, simple request, or answer based on supplied material."
        difficult = "Requires discovering a solution, reasoning about interactions, large changes or independent review."
    menu = {
        "routine_max": ordinary, "local_medium": ordinary,
        "local_high": "Many routine steps, known approach.",
        "advanced_low": "Specialized execution without further interpretation.",
        "advanced_medium": "Moderately challenging, limited scope." if "advanced_high" in options else difficult,
        "advanced_high": difficult,
        "advanced_xhigh": "Extended reasoning about coupled risks, rollback, loss of data or access.",
        "advanced_max": "Highest stakes. Critical security assessment or extraordinarily hard reasoning.",
    }
    return question(data, SCALE[variant], {k: menu[k] for k in options})


def focused_depth(data, tier, style):
    """Compare depth prompts independently of the earlier model selection."""
    if tier == "local":
        return depth_question(data, tier)
    levels = choices(depth_question(data, tier))
    labels = {
        "low": "Mechanical action with a fully known solution.",
        "medium": "Limited interpretation with a straightforward solution.",
        "high": "Complex coding, diagnosis, independent code review or design.",
        "xhigh": "Serious risk of losing data or access. Recovery or rollback may fail. Deep investigation of coupled failures.",
        "max": "Exceptional difficulty requiring exhaustive analysis beyond standard engineering.",
    }
    if style == "consequences":
        instruction = "Does the decision depend on verifying recovery from a failure? Judge the actual remaining work."
    elif style == "hazard":
        instruction = "How difficult or risky is this task?"
        labels["high"] = "Nontrivial but ordinary engineering work."
        labels["xhigh"] = "Potentially irreversible consequences or loss of access. Verify safety, restoration or rollback."
    else:
        instruction = "Select reasoning depth for the unresolved part of the task."
        labels["high"] = "Engineering analysis or complex problem solving."
        labels["xhigh"] = "Recovery planning or validation of hazardous changes with interacting failure modes."
    return question(data, instruction, {k: labels[k] for k in levels})

# More granular descriptions for the intermediate native Sol ceilings.
DEPTH_VARIANTS = ("stakes", "discovery", "impact", "ladder")


def native_depth_question(data, variant):
    options = choices(data)
    easy = "Simple or routine. Clear, concrete steps."
    high = "Complex or ambiguous. Requires reasoning and judgment."
    top = "High stakes, failed fixes, extensive implementation or verification of safety and recovery."
    instruction = "How complex is the current request?"
    if variant in ("impact", "ladder"):
        easy = "Known solution, routine edits or direct work with supplied information."
        high = "Investigate, debug, design or resolve an unclear requirement."
        top = "Critical review, safety or security, failed approaches, complex system changes or recovery risks."
    if variant in ("discovery", "ladder"):
        instruction = "Which level of reasoning does the remaining task require?"
    descriptions = {
        "routine_max": easy,
        "advanced_low": "Specialized execution without further interpretation.",
        "advanced_medium": "Moderately challenging, limited scope.",
        "advanced_high": high if "advanced_xhigh" in options else "Complex, uncertain or risky work requiring independent judgment.",
        "advanced_xhigh": top,
        "advanced_max": LEVEL["max"],
    }
    return question(data, instruction, {k: descriptions[k] for k in options})
