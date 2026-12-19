"""Per-prompt history handoff to the integrated Modal node.

No dependency on a particular bridge installation directory. Only the
currently activated execution links are used to defer history. The archive
is prepared locally by DanbooruBrowser exactly as before.
"""


def _context():
    try:
        from comfy_execution.utils import get_executing_context
        from comfy_execution.progress import get_progress_state
        ctx = get_executing_context()
        if ctx is not None:
            registry = get_progress_state()
            if registry.prompt_id == ctx.prompt_id:
                return ctx, registry
    except (ImportError, AttributeError):
        pass
    return None, None


def integrated_fingerprint():
    ctx, registry = _context()
    if ctx is None:
        return ""
    graph = registry.dynprompt.get_original_prompt()
    stack = [key for key, node in graph.items()
             if node.get("class_type") == "ModalGenerate"]
    visited = set()
    while stack:
        key = stack.pop()
        if key == ctx.node_id:
            return ctx.prompt_id
        if key in visited:
            continue
        visited.add(key)
        node = graph.get(key, {})
        for v in node.get("inputs", {}).values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str) and type(v[1]) is int and v[0] in graph:
                stack.append(v[0])
    return ""


def defer_for_integrated(execution_list, pids):
    """Return whether to retain the ordinary local-history event.

    Register accepted-history candidates only along active strong links,
    not from the full workflow. Unselected lazy branches never execute here.
    Stop traversal at ModalGenerate; its downstream SaveImage is not a
    separate local generation. A shared independent output retains its own
    ordinary local event.
    """
    ctx, registry = _context()
    if ctx is None or execution_list is None:
        return True
    if not integrated_fingerprint():
        return True
    stack = [ctx.node_id]
    visited, targets = set(), set()
    ordinary = False
    while stack:
        key = stack.pop()
        if key in visited:
            continue
        visited.add(key)
        node = registry.dynprompt.get_node(key)
        if node.get("class_type") == "ModalGenerate":
            targets.add(key)
            continue
        children = [k for k, slots in execution_list.blocking.get(key, {}).items()
                    if any(slots.values())]
        if children:
            stack.extend(children)
        else:
            ordinary = True
    if targets:
        ledger = getattr(registry, "_danbooru_modal_history", None)
        if ledger is None:
            ledger = registry._danbooru_modal_history = {}
        for key in targets:
            ledger.setdefault(key, set()).update(pids)
    return ordinary or not targets


def history_for(node_id):
    ctx, registry = _context()
    if ctx is None:
        return []
    return sorted(getattr(registry, "_danbooru_modal_history", {}).get(str(node_id), set()))
