# -*- coding: utf-8 -*-
"""vf_lint - attrape les NameError de portee AU COMPILE-TIME (sans execution).

Motivation : le run tg-generate 48432828739 a brule 33 minutes de CI puis est
mort sur `NameError: name 'buzz' is not defined` - `buzz` etait calcule dans
run_pipeline mais utilise dans run_pipeline_movie. Aucun test unitaire ne
pouvait le voir : le chemin fautif demande un film de 2 h, un transcript et
un montage.

Ce module fait UNE chose : pour chaque fonction, lister les noms LUS qui ne
sont NI des parametres, NI assignes/importes dans la fonction, NI des noms du
module, NI des builtins. C'est exactement la classe de bug ci-dessus, et ca
tourne en millisecondes sur tout le depot.

Portee volontairement conservatrice (aucun flux de donnees, pas de "unused" -
seulement "ce nom n'existe nulle part") :

    python vf_lint.py bot.py vf_*.py      # 0 = propre, 1 = noms indefinis
"""
import ast
import builtins
import sys
from pathlib import Path

_BUILTINS = set(dir(builtins))
_IGNORE = {"self", "cls", "__file__", "__name__", "__doc__", "__package__"}


def _target_names(node, out):
    """Enregistre les noms LIES par une cible d'affectation/for/with."""
    if isinstance(node, ast.Name):
        out.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            _target_names(elt, out)
    elif isinstance(node, ast.Starred):
        _target_names(node.value, out)


def _collect_bindings(body):
    """Noms lies n'importe ou dans `body` (hors portees imbriquees)."""
    bound = set()
    stack = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
            # decorateurs / valeurs par defaut : evalues dans NOTRE portee
            stack.extend(node.decorator_list)
            if hasattr(node, "args"):
                stack.extend(node.args.defaults)
                stack.extend([d for d in node.args.kw_defaults if d is not None])
        elif isinstance(node, ast.Lambda):
            continue
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for al in node.names:
                bound.add((al.asname or al.name).split(".")[0])
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                _target_names(t, bound)
            stack.append(node.value)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            _target_names(node.target, bound)
            if node.value is not None:
                stack.append(node.value)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            _target_names(node.target, bound)
            stack.append(node.iter)
            stack.extend(node.body + node.orelse)
        elif isinstance(node, ast.comprehension):
            _target_names(node.target, bound)
            stack.append(node.iter)
            stack.extend(node.ifs)
        elif isinstance(node, ast.withitem):
            if node.optional_vars is not None:
                _target_names(node.optional_vars, bound)
            stack.append(node.context_expr)
        elif isinstance(node, ast.ExceptHandler):
            if node.name:
                bound.add(node.name)
            stack.extend(node.body)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, ast.NamedExpr):
            _target_names(node.target, bound)
            stack.append(node.value)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        else:
            stack.extend(ast.iter_child_nodes(node))
    return bound


def _collect_loads(body):
    """Noms LUS (hors corps de fonctions/lambdas imbriquees)."""
    loads = set()
    stack = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue          # portee separee : auditee a part
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            loads.add(node.id)
            continue
        stack.extend(ast.iter_child_nodes(node))
    return loads


def _module_names(tree):
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for al in node.names:
                names.add((al.asname or al.name).split(".")[0])
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                _target_names(t, names)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            _target_names(node.target, names)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            _target_names(node.target, names)
        elif isinstance(node, ast.Try):
            for h in node.handlers:
                if h.name:
                    names.add(h.name)
    return names


def _declared_global(body):
    out = set()
    for node in body:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Global):
                out.update(sub.names)
    return out


def _line_of(fn, name):
    best = None
    for node in ast.walk(fn):
        if isinstance(node, ast.Name) and node.id == name:
            line = getattr(node, "lineno", fn.lineno)
            if best is None or line < best:
                best = line
    return best or fn.lineno


def _params(args):
    out = {a.arg for a in list(args.posonlyargs) + list(args.args)
           + list(args.kwonlyargs)}
    if args.vararg:
        out.add(args.vararg.arg)
    if args.kwarg:
        out.add(args.kwarg.arg)
    return out


def _report(scope, body, allowed, label, mod, problems):
    """Compare les noms lus de `body` a ce qui est accessible (`allowed`)."""
    globs = _declared_global(body)
    for name in _collect_loads(body) - allowed - mod - _BUILTINS - _IGNORE - globs:
        problems.add((_line_of(scope, name), label, name))


def _walk(scopes, ancestors, mod, problems):
    """Descend l'arbre en propageant les noms capturables (closures)."""
    for node in scopes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            allowed = ancestors | _collect_bindings(body) | _params(node.args)
            _report(node, body, allowed, node.name, mod, problems)
            _walk(body, allowed, mod, problems)
        elif isinstance(node, ast.Lambda):
            body = [node.body]
            allowed = ancestors | _collect_bindings(body) | _params(node.args)
            _report(node, body, allowed, "<lambda>", mod, problems)
            _walk(body, allowed, mod, problems)
        elif isinstance(node, ast.ClassDef):
            # une methode ne capture PAS la portee de classe
            _walk(node.body, ancestors, mod, problems)
        else:
            _walk(list(ast.iter_child_nodes(node)), ancestors, mod, problems)


def audit(path):
    """Retourne [(ligne, fonction, nom)] des noms indefinis de `path`."""
    src = Path(path).read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(src, filename=str(path))
    # noms du module : y compris ceux lies dans un `try:`/`if:` de niveau
    # module (ex. `_FETCH = None` dans un try) - sinon faux positifs.
    mod = _module_names(tree) | _collect_bindings(tree.body)
    problems = set()
    _walk(tree.body, set(), mod, problems)
    return sorted(problems)


def main(argv):
    files = []
    for a in argv[1:]:
        p = Path(a)
        if p.is_dir():
            files.extend(sorted(p.rglob("*.py")))
        else:
            found = sorted(Path().glob(a))
            files.extend(found or [p])
    seen, total = set(), 0
    for f in files:
        key = str(Path(f).resolve())
        if key in seen or not Path(f).is_file():
            continue
        seen.add(key)
        try:
            probs = audit(f)
        except SyntaxError as exc:
            print("%s: SYNTAX ERROR %s" % (f, exc))
            total += 1
            continue
        for line, fn, name in probs:
            print("%s:%d: [%s] nom indefini: %s" % (f, line, fn, name))
            total += 1
    print("vf_lint: %d fichier(s), %d nom(s) indefini(s)" % (len(seen), total))
    return 0 if total == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
