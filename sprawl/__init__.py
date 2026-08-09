"""sprawl - extract · build · cluster · analyze · report."""


def __getattr__(name):
    # Lazy imports so `sprawl install` works before heavy deps are in place.
    _map = {
        "extract": ("sprawl.extract", "extract"),
        "collect_files": ("sprawl.extract", "collect_files"),
        "build_from_json": ("sprawl.build", "build_from_json"),
        "cluster": ("sprawl.cluster", "cluster"),
        "score_all": ("sprawl.cluster", "score_all"),
        "cohesion_score": ("sprawl.cluster", "cohesion_score"),
        "god_nodes": ("sprawl.analyze", "god_nodes"),
        "surprising_connections": ("sprawl.analyze", "surprising_connections"),
        "suggest_questions": ("sprawl.analyze", "suggest_questions"),
        "generate": ("sprawl.report", "generate"),
        "to_json": ("sprawl.export", "to_json"),
        "to_html": ("sprawl.export", "to_html"),
        "to_webgl_html": ("sprawl.export", "to_webgl_html"),
        "to_svg": ("sprawl.export", "to_svg"),
        "to_canvas": ("sprawl.export", "to_canvas"),
        "to_wiki": ("sprawl.wiki", "to_wiki"),
        "reflect": ("sprawl.reflect", "reflect"),
        "save_query_result": ("sprawl.ingest", "save_query_result"),
    }
    if name in _map:
        import importlib
        mod_name, attr = _map[name]
        mod = importlib.import_module(mod_name)
        return getattr(mod, attr)
    raise AttributeError(f"module 'sprawl' has no attribute {name!r}")
