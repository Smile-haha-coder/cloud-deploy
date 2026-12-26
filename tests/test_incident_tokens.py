import re

from backend.incident_logs import collector


def token_matcher():
    script = collector("api", 5)
    compile(script, "<collector>", "exec")
    start = script.index("    tokens=re.compile(")
    end = script.index("    for raw in rows[", start)
    scope = {"re": re}
    exec("\n".join(line[4:] for line in script[start:end].splitlines()), scope)
    return lambda text: [token for match in scope["tokens"].finditer(text)
                         if (token := scope["safe_token"](match.group()))]


def test_incident_tokens_are_relevant_and_redacted():
    match = token_matcher()
    assert match("NullPointerException OutOfMemoryError") == ["NullPointerException", "OutOfMemoryError"]
    assert match("CustomerSecretException TenantNameError") == ["自定义 Exception", "自定义 Error"]
    assert match("timeout no space left on device permission denied") == [
        "timeout", "no space left on device", "permission denied"]
    assert match("exitCode=137 exit status: 2 return code=0 error=") == ["退出码 137", "退出码 2"]
    assert match("error=  password=secret") == []
    assert match("ERROR TenantError") == ["ERROR", "自定义 Error"]
