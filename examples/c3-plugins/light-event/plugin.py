"""Record a small event locally. No imports, hardware writes or network traffic."""


def run(ctx, arguments):
    name = ctx.settings.get("name", "desk")
    if not isinstance(name, str) or not 1 <= len(name) <= 24:
        return {"status": "invalid_name"}
    if ctx.sample is None:
        return {"status": "manual", "name": name}
    if not ctx.sample.get("valid"):
        return {"status": "ignored"}
    # This rule is bound to illuminance (lx). The runtime also records our return value.
    ctx.emit({"event": "bright", "name": name, "lux": ctx.sample["value"]})
    return {"status": "recorded"}
