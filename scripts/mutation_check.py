"""Mutation check for the token scope gate.

Each mutant breaks one security rule in a throwaway copy of the code. The token tests must FAIL for it
("killed"). A mutant the tests still pass on ("survived") means a rule is not really covered. A mutant whose
snippet can't be found is an error, so the check can't pass by silently doing nothing.

    python -m scripts.mutation_check
"""
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
T, A = "shelf/tokens.py", "web/api_v1.py"
MUTANTS = [
    ("scope gate always allows", T, "    return required in granted", "    return True"),
    ("scope gate allows any scope at all", T, "    return required in granted", "    return bool(granted)"),
    ("scope gate matches by prefix (agents:* style)", T, "    return required in granted",
     "    return any(g.split(':')[0] == required.split(':')[0] for g in granted)"),
    ("route skips the scope check", A, "if scope is not None and not principal.has(scope):", "if False:"),
    ("minting skips the authenticator unlock", T, "        if not operator_unlocked:\n            raise MfaRequired",
     "        if False:\n            raise MfaRequired"),
    ("anyone, not just the operator, can mint", T, "        if not is_operator:\n            raise TokenError",
     "        if False:\n            raise TokenError"),
    ("token inherits operator powers", T, '        return self.has("operator:access")', "        return True"),
    ("token inherits the payment exemption", T, '        return self.has("billing:exempt")', "        return True"),
    ("operator lock not applied to tokens", A,
     "        if not principal.operator:\n            access.set_locked_operator(principal.user_id)",
     "        if False:\n            access.set_locked_operator(principal.user_id)"),
    ("expired tokens accepted", T, 'if row["expires_at"] <= now:', "if False:"),
    ("revoked tokens accepted", T, 'if row["revoked_at"] is not None:', "if False:"),
    ("secret not verified against the stored hash", T,
     "if not hmac.compare_digest(stored, _hash(secret)) or not row:", "if not row:"),
    ("operator-scope tokens get the long lifetime", T,
     'if set(scopes) & set(OPERATOR_SCOPES):', "if False:"),
    ("token exemption ignores the token's own scope", T,
     'return bool(row) and scope_allows(json.loads(row["scopes"]), "billing:exempt")', "return bool(row)"),
    ("token exemption ignores revocation", T, "AND t.revoked_at IS NULL", "AND 1 = 1"),
    ("token uses are not audited", T, '        self._audit(principal.user_id, "token.used"', "        (lambda *a, **k: None)(principal.user_id, \"token.used\""),
    ("owner who lost operator role keeps access", T, "if not self.store.is_operator(row[\"user_id\"]):", "if False:"),
]


def run(mutant) -> tuple[str, str]:
    name, rel, old, new = mutant
    work = Path(tempfile.mkdtemp(prefix="mut-"))
    try:
        for part in ("shelf", "web", "tests", "docs", "scripts"):
            shutil.copytree(ROOT / part, work / part, ignore=shutil.ignore_patterns("__pycache__", "data"))
        shutil.copy(ROOT / "pytest.ini", work / "pytest.ini")
        target = work / rel
        text = target.read_text()
        if text.count(old) != 1:
            return name, f"ERROR (snippet found {text.count(old)} times)"
        target.write_text(text.replace(old, new))
        proc = subprocess.run([sys.executable, "-m", "pytest", "tests/test_tokens.py", "-x", "-q", "-p",
                               "no:cacheprovider", "--tb=no", "--show-capture=no"],
                              cwd=work, capture_output=True, text=True, timeout=600)
        return name, "SURVIVED" if proc.returncode == 0 else "killed"
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    base = subprocess.run([sys.executable, "-m", "pytest", "tests/test_tokens.py", "-q", "-p", "no:cacheprovider",
                           "--tb=no", "--show-capture=no"], cwd=ROOT, capture_output=True, text=True)
    if base.returncode != 0:
        print("The unmutated tests fail; fix them before mutation testing.")
        sys.exit(2)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, MUTANTS))
    for name, outcome in results:
        print(f"{outcome:9} {name}")
    bad = [n for n, o in results if o != "killed"]
    print(f"\n{len(results) - len(bad)}/{len(results)} mutants killed")
    sys.exit(1 if bad else 0)
