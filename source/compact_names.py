"""Build-only identifier compaction for the two embedded worker modules."""

import ast
from collections import Counter
from itertools import chain, product
import keyword
from string import ascii_letters
import symtable


FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
# Names used by the appended entry call, the loader and the named pipe interface.
KEEP = {"entry", "render", "service", "COMMAND_HASH", "RENDER_CODE", "self"}


def _functions(tree):
    # A function and its nested closures share one substitution table. Methods
    # have independent locals, but their names are part of the class interface.
    for item in tree.body:
        if isinstance(item, FUNCTIONS):
            yield item
        elif isinstance(item, ast.ClassDef):
            yield from (child for child in item.body if isinstance(child, FUNCTIONS))


def _identifiers(node):
    for item in ast.walk(node):
        if isinstance(item, ast.Name):
            yield item.id
        elif isinstance(item, ast.arg):
            yield item.arg
        elif isinstance(item, (*FUNCTIONS, ast.ClassDef)):
            yield item.name
        elif isinstance(item, ast.ExceptHandler) and item.name:
            yield item.name


def _bindings(node):
    for item in ast.walk(node):
        if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store):
            yield item.id
        elif isinstance(item, ast.arg):
            yield item.arg
        elif isinstance(item, FUNCTIONS) and item is not node:
            yield item.name
        elif isinstance(item, ast.ExceptHandler) and item.name:
            yield item.name


def _allocate(node, candidates, taken):
    counts = Counter(_identifiers(node))
    pool = chain(ascii_letters, map("".join, product(ascii_letters, repeat=2)))
    free = (name for name in pool if name not in taken)
    result = {}
    for name in sorted(candidates, key=lambda n: (-counts[n], n)):
        if len(name) > 1 and not name.startswith("__"):
            short = next(free, None)
            if short and len(short) < len(name):
                result[name] = short
    return result


def _protected(tree, module):
    keep = set(KEEP)
    for node in ast.walk(tree):
        if isinstance(node, ast.alias):
            if node.name == "*":
                return None
            keep.add(node.asname or node.name.split(".")[0])
        elif isinstance(node, ast.keyword) and node.arg:
            keep.add(node.arg)
        elif isinstance(node, ast.arguments):
            keep.update(arg.arg for arg in node.kwonlyargs)
        elif isinstance(node, ast.Global):
            keep.update(node.names)
        elif isinstance(node, ast.ClassDef):
            if node not in tree.body:
                return None
            keep.add(node.name)
        elif isinstance(node, ast.Name) and node.id in {"globals", "locals", "vars", "eval"}:
            return None
        elif isinstance(node, ast.Call):
            function = node.func.id if isinstance(node.func, ast.Name) else None
            # The controller executes the payloads with separate globals. Its
            # dict(**values) builds a log record and binds no Python parameters.
            if function == "exec" and len(node.args) < 2:
                return None
            if any(key.arg is None for key in node.keywords) and (function != "dict" or "dict" in module):
                return None
        elif isinstance(node, ast.Match) or getattr(node, "type_params", None):
            return None

    # A module substitution reaches class bodies. A local substitution cannot.
    # An unresolved global may share a spelling with a local in a sibling closure.
    scopes = [symtable.symtable(ast.unparse(tree), "<worker>", "exec")]
    while scopes:
        scope = scopes.pop()
        scopes.extend(scope.get_children())
        for symbol in scope.get_symbols():
            name = symbol.get_name()
            if ((symbol.is_global() and name not in module)
                    or (scope.get_type() == "class" and symbol.is_local() and name in module)):
                keep.add(name)
    return keep


def plan(tree):
    module = {item.name for item in tree.body if isinstance(item, FUNCTIONS)}
    for item in tree.body:
        if isinstance(item, ast.Assign):
            module.update(n.id for target in item.targets for n in ast.walk(target)
                          if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    keep = _protected(tree, module)
    if keep is None:
        return [{} for _ in chain([tree], _functions(tree))]

    taken = set(_identifiers(tree)) | keep | set(keyword.kwlist)
    outer = _allocate(tree, module - keep, taken)
    taken.update(outer.values())
    tables = [outer]
    for function in _functions(tree):
        local = set(_bindings(function)) - keep - module
        tables.append(_allocate(function, local, taken))
    return tables


def _apply(node, table):
    for item in ast.walk(node):
        if isinstance(item, ast.Name):
            item.id = table.get(item.id, item.id)
        elif isinstance(item, ast.arg):
            item.arg = table.get(item.arg, item.arg)
        elif isinstance(item, FUNCTIONS) and item is not node:
            item.name = table.get(item.name, item.name)
        elif isinstance(item, ast.ExceptHandler) and item.name:
            item.name = table.get(item.name, item.name)
        elif isinstance(item, ast.Nonlocal):
            item.names = [table.get(name, name) for name in item.names]


def rename(tree, tables):
    _apply(tree, tables[0])
    for function, table in zip(_functions(tree), tables[1:], strict=True):
        _apply(function, table)


def shorten(source):
    tree = ast.parse(source)
    rename(tree, plan(tree))
    return ast.unparse(tree)
