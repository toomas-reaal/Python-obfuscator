#!/usr/bin/env python3
"""Translate Python modules or obfuscate expressions using lambdas."""

import argparse
import ast
from base64 import b85encode
import copy
from dataclasses import dataclass, field
import __future__
from importlib.util import MAGIC_NUMBER
import marshal
from pathlib import Path
import random
import sys
import tokenize
from types import CodeType
import zlib


# This expression is copied into the generated module. Names beginning with
# _l_ are replaced with a prefix unused by the input source.
RUNTIME = """\
(lambda _l_module, _l_b:
    (lambda _l_operator, _l_end, _l_break, _l_continue, _l_throw:
        (lambda _l_raise, _l_bind, _l_run, _l_loop:
            (lambda _l_global, _l_local, _l_delete, _l_function, _l_from, _l_class_read:
                BODY
            )(
                lambda key: _l_module[key] if key in _l_module else
                    _l_b[key] if key in _l_b else
                    _l_raise(_l_b['NameError']("name %r is not defined" % key)),
                lambda frame, key, error: frame[key] if key in frame else
                    _l_raise(error("unbound name %r" % key)),
                lambda frame, key, error: frame.__delitem__(key) if key in frame else
                    _l_raise(error("unbound name %r" % key)),
                lambda fn, name, qualname, doc: (
                    _l_b['setattr'](fn, '__name__', name),
                    _l_b['setattr'](fn, '__qualname__', qualname),
                    _l_b['setattr'](fn, '__doc__', doc),
                    fn
                )[-1],
                lambda module, key:
                    (lambda value:
                        value if value is not _l_end else
                        (lambda fallback:
                            fallback if fallback is not _l_end else
                            _l_raise(_l_b['ImportError'](
                                "cannot import name %r from %r" % (key, module.__name__)
                            ))
                        )(_l_b['__import__']('sys').modules.get(
                            module.__name__ + '.' + key, _l_end
                        ))
                    )(_l_b['getattr'](module, key, _l_end)),
                lambda frame, key, fallback: frame[key] if key in frame else fallback()
            )
        )(
            lambda error, cause=_l_end:
                (lambda normalize:
                    (lambda exception: (
                        _l_b['BaseException'].__cause__.__set__(
                            exception, None if cause is None else normalize(cause)
                        ) if cause is not _l_end else None,
                        _l_throw(exception)
                    )[1])(normalize(error))
                )(lambda value:
                    value() if _l_b['isinstance'](value, _l_b['type'])
                    and _l_b['issubclass'](value, _l_b['BaseException']) else
                    value if _l_b['isinstance'](value, _l_b['BaseException']) else
                    _l_throw(_l_b['TypeError']('exceptions must derive from BaseException'))
                ),
            lambda frame, key, value: (frame.__setitem__(key, value), value)[1],
            lambda statements:
                (lambda state: (
                    [None for statement in statements
                     if state[0] is None and state.__setitem__(0, statement())],
                    state[0]
                )[1])([None]),
            lambda step, otherwise:
                (lambda state: (
                    [None for _ in _l_b['iter'](lambda: state[0] is None, False)
                     if (signal := step()) is not None and signal is not _l_continue
                     and state.__setitem__(0, signal)],
                    otherwise() if state[0] is _l_end else
                    None if state[0] is _l_break else state[0]
                )[1])([None])
        )
    )(
        lambda: _l_b['__import__']('operator'),
        _l_b['object'](), _l_b['object'](), _l_b['object'](),
        lambda error:
            (lambda future: (future.set_exception(error), future.result())[1])(
                _l_b['__import__']('concurrent.futures', fromlist=('Future',)).Future()
            )
    )
)((lambda: None).__globals__, (lambda: None).__builtins__)
"""

FRAGMENT_LOADER = """\
(lambda env, builtins, cache:
    (lambda load:
        lambda payload, fresh=False:
            (lambda fn: fn.__class__(fn.__code__, env) if fresh else fn)(
                cache[payload] if payload in cache else
                (lambda fn: (cache.__setitem__(payload, fn), fn)[1])(
                    load('types').FunctionType(
                        load('marshal').loads(load('zlib').decompress(load('base64').b85decode(payload)))[
                            0 if __debug__ else (2 if load('sys').flags.optimize >= 2 else 1)
                        ],
                        env
                    )
                ) if load('importlib.util', fromlist=('MAGIC_NUMBER',)).MAGIC_NUMBER == MAGIC else
                (lambda: (yield))().throw(builtins['RuntimeError'](
                    'This file requires the Python bytecode version used to generate it'
                ))
            )
    )(builtins['__import__'])
)((lambda: None).__globals__, (lambda: None).__builtins__, {})
"""

FRAME_OPERATIONS = {
    "_getframe", "_getframemodulename", "currentframe", "getclosurevars", "getframeinfo",
    "getinnerframes", "getouterframes", "getsource", "getsourcelines", "setprofile", "settrace",
    "breakpoint", "dir", "eval", "exec", "locals", "vars",
}
SOURCE_INSPECTION = {"getsource", "getsourcelines", "getclosurevars"}
FUTURE_FLAGS = sum(getattr(__future__, feature).compiler_flag for feature in __future__.all_feature_names)

AUGMENTED_OPERATORS = {
    ast.Add: "iadd", ast.Sub: "isub", ast.Mult: "imul", ast.MatMult: "imatmul",
    ast.Div: "itruediv", ast.FloorDiv: "ifloordiv", ast.Mod: "imod",
    ast.Pow: "ipow", ast.LShift: "ilshift", ast.RShift: "irshift",
    ast.BitOr: "ior", ast.BitXor: "ixor", ast.BitAnd: "iand",
}


def name(identifier, context=None):
    return ast.Name(id=identifier, ctx=context if context is not None else ast.Load())


def literal(value):
    return ast.Constant(value=value)


def call(function, *args):
    return ast.Call(func=function, args=list(args), keywords=[])


def attribute(value, identifier):
    return ast.Attribute(value=value, attr=identifier, ctx=ast.Load())


def subscript(value, index, context=None):
    return ast.Subscript(
        value=value, slice=index, ctx=context if context is not None else ast.Load()
    )


def tuple_expr(*items):
    return ast.Tuple(elts=list(items), ctx=ast.Load())


def lambda_expr(body, *parameters, defaults=()):
    return ast.Lambda(
        args=ast.arguments(
            posonlyargs=[], args=[ast.arg(arg=parameter) for parameter in parameters],
            vararg=None, kwonlyargs=[], kw_defaults=[], kwarg=None, defaults=list(defaults),
        ),
        body=body,
    )


def sequence(*expressions):
    return subscript(tuple_expr(*expressions), literal(len(expressions) - 1))


def is_(left, right):
    return ast.Compare(left=left, ops=[ast.Is()], comparators=[right])


def parameters(arguments):
    result = arguments.posonlyargs + arguments.args + arguments.kwonlyargs
    return result + [arg for arg in (arguments.vararg, arguments.kwarg) if arg is not None]


class ModuleAnnotations(ast.NodeTransformer):
    """Keep annotation state shared across direct code and native fragments."""

    def __init__(self, flags):
        self.postponed = bool(flags & __future__.annotations.compiler_flag)
        self.lazy = sys.version_info >= (3, 14) and not self.postponed
        self.present = False
        self.deferred = []

    def visit_FunctionDef(self, node):
        return node

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

    @classmethod
    def index_parts(cls, node):
        if isinstance(node, ast.Slice):
            return [part for part in (node.lower, node.upper, node.step) if part is not None]
        if isinstance(node, ast.Tuple):
            return [part for item in node.elts for part in cls.index_parts(item)]
        return [node]

    def visit_AnnAssign(self, node):
        self.present = True
        target = node.target
        statements = []
        if node.value is not None:
            statements.append(ast.Assign(targets=[target], value=node.value))
        elif isinstance(target, (ast.Attribute, ast.Subscript)):
            statements.append(ast.Expr(value=target.value))
            if isinstance(target, ast.Subscript):
                statements.extend(ast.Expr(value=part) for part in self.index_parts(target.slice))

        if node.simple and self.lazy:
            index = len(self.deferred)
            annotation = copy.deepcopy(node)
            annotation.value = None
            self.deferred.append(annotation)
            statements.append(ast.Expr(value=call(
                attribute(name("__conditional_annotations__"), "add"), literal(index)
            )))
        elif node.simple:
            value = literal(ast.unparse(node.annotation)) if self.postponed else node.annotation
            target = subscript(name("__annotations__"), literal(target.id), ast.Store())
            statements.append(ast.Assign(targets=[target], value=value))
        elif sys.version_info < (3, 14) and not self.postponed:
            statements.append(ast.Expr(value=node.annotation))
        # A non-simple annotation can have no runtime effect. Keep a pass
        # so a surrounding suite stays valid when compiled as a fragment.
        return [ast.copy_location(stmt, node) for stmt in statements or [ast.Pass()]]


class Bindings(ast.NodeVisitor):
    """Collect names whose bindings belong to one function."""

    def __init__(self):
        self.locals = set()
        self.globals = set()
        self.nonlocals = set()

    def visit_Name(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.locals.add(node.id)

    def visit_Global(self, node):
        self.globals.update(node.names)

    def visit_Nonlocal(self, node):
        self.nonlocals.update(node.names)

    def visit_FunctionDef(self, node):
        self.locals.add(node.name)
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit_Lambda(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node):
        for default in node.args.defaults + node.args.kw_defaults:
            if default is not None:
                self.visit(default)

    def visit_Import(self, node):
        for alias in node.names:
            self.locals.add(alias.asname or alias.name.split(".")[0])

    visit_ImportFrom = visit_Import

    def visit_ListComp(self, node):
        # Iteration targets are local to the comprehension. Assignment
        # expressions elsewhere bind in the enclosing function.
        for generator in node.generators:
            self.visit(generator.iter)
            for predicate in generator.ifs:
                self.visit(predicate)
        if isinstance(node, ast.DictComp):
            self.visit(node.key)
            self.visit(node.value)
        else:
            self.visit(node.elt)

    visit_SetComp = visit_DictComp = visit_GeneratorExp = visit_ListComp

    def visit_ClassDef(self, node):
        self.locals.add(node.name)


@dataclass
class Scope:
    kind: str
    frame: str
    parent: "Scope | None" = None
    qualname: str = ""
    bindings: Bindings = field(default_factory=Bindings)
    targets: dict = field(default_factory=dict)

    def owner(self, identifier):
        scope = self
        while scope.kind != "module":
            if scope.kind == "class" and scope is not self:
                scope = scope.parent
                continue
            if identifier in scope.bindings.globals:
                break
            if identifier in scope.bindings.locals or identifier in scope.targets:
                return scope
            scope = scope.parent
        while scope.kind != "module":
            scope = scope.parent
        return scope


class UnsupportedSyntax(SyntaxError):
    """Direct lambda translation does not cover this syntax."""


class Expressions(ast.NodeTransformer):
    """Keep Python expressions native and redirect source name accesses."""

    def __init__(self, compiler, scope):
        self.compiler = compiler
        self.scope = scope

    def generic_visit(self, node):
        if isinstance(node, ast.expr) and type(node) not in (
            ast.Attribute, ast.BinOp, ast.BoolOp, ast.Call, ast.Compare, ast.Constant,
            ast.Dict, ast.FormattedValue, ast.IfExp, ast.JoinedStr, ast.List, ast.Set,
            ast.Slice, ast.Starred, ast.Subscript, ast.Tuple, ast.UnaryOp,
        ):
            self.compiler.unsupported(node)
        return super().generic_visit(node)

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load) and node.id in self.compiler.frame_names:
            self.compiler.unsupported(node, "frame-sensitive name")
        owner = self.scope.owner(node.id)
        if owner.kind == "comprehension":
            return name(owner.targets[node.id], node.ctx)
        if not isinstance(node.ctx, ast.Load):
            return subscript(name(owner.frame), literal(node.id), node.ctx)
        if node.id == "__debug__":
            return node
        key = literal(node.id)
        if owner.kind in ("module", "class"):
            loaded = self.compiler.runtime("global", key)
        else:
            error = "UnboundLocalError" if owner is self.scope else "NameError"
            loaded = self.compiler.runtime(
                "local", name(owner.frame), key, self.compiler.builtin(error)
            )
        if self.scope.kind == "class" and node.id not in self.scope.bindings.globals:
            return self.compiler.runtime("class_read", name(self.scope.frame), key, lambda_expr(loaded))
        return loaded

    def visit_NamedExpr(self, node):
        scope = self.scope
        while scope.kind == "comprehension":
            scope = scope.parent
        owner = scope.owner(node.target.id)
        return self.compiler.runtime(
            "bind", name(owner.frame), literal(node.target.id), self.visit(node.value)
        )

    def visit_Attribute(self, node):
        if isinstance(node.ctx, ast.Load) and node.attr in FRAME_OPERATIONS:
            self.compiler.unsupported(node, "frame-sensitive attribute")
        return self.generic_visit(node)

    def visit_Lambda(self, node):
        return self.compiler.function(node, self.scope)

    def visit_ListComp(self, node):
        # CPython inlines eager comprehensions starting in 3.12. Generator
        # expressions keep their own entry in the qualified name.
        qualname = self.scope.qualname
        if isinstance(node, ast.GeneratorExp) or sys.version_info < (3, 12):
            comp_name = {
                ast.ListComp: "<listcomp>", ast.SetComp: "<setcomp>",
                ast.DictComp: "<dictcomp>", ast.GeneratorExp: "<genexpr>",
            }[type(node)]
            qualname = self.compiler.qualified_name(self.scope, comp_name)
        scope = Scope("comprehension", "", self.scope, qualname)
        for generator in node.generators:
            if generator.is_async:
                self.compiler.unsupported(generator.iter, "asynchronous comprehension")
            for part in ast.walk(generator.target):
                if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store):
                    if part.id not in scope.targets:
                        scope.targets[part.id] = self.compiler.fresh()
        inner = Expressions(self.compiler, scope)
        for index, generator in enumerate(node.generators):
            generator.iter = (self if index == 0 else inner).visit(generator.iter)
            generator.target = inner.visit(generator.target)
            generator.ifs = [inner.visit(condition) for condition in generator.ifs]
        if isinstance(node, ast.DictComp):
            node.key, node.value = inner.visit(node.key), inner.visit(node.value)
        else:
            node.elt = inner.visit(node.elt)
        return node

    visit_SetComp = visit_DictComp = visit_GeneratorExp = visit_ListComp


class Compiler:
    def __init__(self, source, filename, flags, prefer_native_scopes):
        self.source = source
        self.filename = filename
        self.flags = flags
        self.prefer_native_scopes = prefer_native_scopes
        self.frame_names = set(FRAME_OPERATIONS)
        self.inspected_names = set()
        self.has_fragments = False
        self.prefix = "_l_"
        while self.prefix in source:
            self.prefix += "_"
        self.counter = 0

    def symbol(self, identifier):
        return self.prefix + identifier

    def fresh(self):
        self.counter += 1
        return self.symbol(str(self.counter))

    def runtime(self, identifier, *arguments):
        return call(name(self.symbol(identifier)), *arguments)

    def builtin(self, identifier):
        return subscript(name(self.symbol("b")), literal(identifier))

    def doc_enabled(self):
        sys_module = call(self.builtin("__import__"), literal("sys"))
        optimize = attribute(attribute(sys_module, "flags"), "optimize")
        return ast.Compare(left=optimize, ops=[ast.Lt()], comparators=[literal(2)])

    def unsupported(self, node, feature=None):
        line = node.lineno
        description = feature or type(node).__name__
        raise UnsupportedSyntax(
            f"unsupported syntax: {description}",
            (self.filename, line, node.col_offset + 1, self.source.splitlines()[line - 1]),
        )

    def expression(self, node, scope):
        return Expressions(self, scope).visit(copy.deepcopy(node))

    def block(self, statements, scope):
        return self.runtime(
            "run", tuple_expr(*(lambda_expr(self.step(stmt, scope)) for stmt in statements))
        )

    def step(self, node, scope):
        try:
            return self.statement(node, scope)
        except UnsupportedSyntax:
            if scope.kind != "module":
                raise
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                try:
                    return self.native_definition(node, scope)
                except UnsupportedSyntax:
                    # The definition itself needs native semantics, for
                    # example to build annotations or evaluate a decorator.
                    pass
            try:
                return self.native_statement(node)
            except SyntaxError:
                # The statement may depend on control flow in an enclosing
                # loop. Let that loop become the fragment instead.
                self.unsupported(node, "statement requires enclosing control flow")

    def native_function(self, codes, *, fresh=False):
        self.has_fragments = True
        variants = [codes[0]]
        for code in codes[1:]:
            variants.append(next((other for other in variants if other == code), code))
        payload = b85encode(zlib.compress(marshal.dumps(tuple(variants)))).decode("ascii")
        arguments = [literal(payload)]
        if fresh:
            arguments.append(literal(True))
        return self.runtime("fragment", *arguments)

    def compile_fragment(self, body):
        fragment = ast.Module(body=body, type_ignores=[])
        return [
            compile(fragment, self.filename, "exec", flags=self.flags, dont_inherit=True, optimize=level)
            for level in range(3)
        ]

    def definition_codes(self, node):
        return [
            next(code for code in shell.co_consts
                 if isinstance(code, CodeType) and code.co_name == node.name)
            for shell in self.compile_fragment([node])
        ]

    def native_statement(self, node):
        body = [node]
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            body.insert(0, ast.copy_location(ast.Pass(), node))
        codes = self.compile_fragment(body)
        return self.discard(call(self.native_function(codes)))

    @staticmethod
    def has_function_annotations(node):
        return getattr(node, "returns", None) is not None or any(
            param.annotation is not None for param in parameters(node.args)
        )

    def native_definition(self, node, scope):
        if getattr(node, "type_params", None) or self.has_function_annotations(node):
            self.unsupported(node, "generic or annotated definition")
        decorators = [self.expression(value, scope) for value in node.decorator_list]
        defaults = [self.expression(value, scope) for value in node.args.defaults]
        keyword_defaults = [
            (param.arg, self.expression(value, scope))
            for param, value in zip(node.args.kwonlyargs, node.args.kw_defaults)
            if value is not None
        ]
        function = self.native_function(self.definition_codes(node), fresh=True)
        if defaults or keyword_defaults:
            identifier = self.fresh()
            function_ref = name(identifier)
            changes = []
            if defaults:
                changes.append(call(
                    self.builtin("setattr"), function_ref, literal("__defaults__"), tuple_expr(*defaults),
                ))
            if keyword_defaults:
                changes.append(call(
                    self.builtin("setattr"), function_ref, literal("__kwdefaults__"),
                    ast.Dict(
                        keys=[literal(key) for key, _ in keyword_defaults],
                        values=[value for _, value in keyword_defaults],
                    ),
                ))
            function = call(lambda_expr(sequence(*changes, function_ref), identifier), function)
        for decorator in reversed(decorators):
            function = call(decorator, function)
        return self.discard(self.set_name(node.name, function, scope))

    def module_control(self, node, scope):
        if any(isinstance(part, (ast.Break, ast.Continue)) for part in ast.walk(node)):
            self.unsupported(node, "native control flow inside a loop")
        parameters = []
        arguments = []

        def callback(expression, *formals):
            parameter = self.fresh()
            parameters.append(parameter)
            arguments.append(lambda_expr(expression, *formals))
            return name(parameter)

        def suite(statements):
            return [ast.Expr(value=call(callback(self.block(statements, scope))))] if statements else []

        if isinstance(node, ast.Try):
            handlers = [
                ast.ExceptHandler(
                    type=call(callback(self.expression(handler.type, scope))) if handler.type is not None else None,
                    name=handler.name,
                    body=suite(handler.body),
                )
                for handler in node.handlers
            ]
            dispatch = ast.Try(
                body=suite(node.body), handlers=handlers,
                orelse=suite(node.orelse), finalbody=suite(node.finalbody),
            )
            exception_names = list(dict.fromkeys(handler.name for handler in handlers if handler.name))
            declarations = [ast.Global(names=exception_names)] if exception_names else []
            body = [*declarations, dispatch]
        else:
            body = suite(node.body)
            for item in reversed(node.items):
                context = call(callback(self.expression(item.context_expr, scope)))
                target = None
                if item.optional_vars is not None:
                    temporary = self.fresh()
                    target = name(temporary, ast.Store())
                    assign = self.assign(self.expression(item.optional_vars, scope), name(temporary))
                    body.insert(0, ast.Expr(value=call(callback(assign, temporary), name(temporary))))
                body = [ast.With(items=[ast.withitem(context_expr=context, optional_vars=target)],
                                 body=body, type_comment=None)]

        type_parameters = {"type_params": []} if "type_params" in ast.FunctionDef._fields else {}
        definition = ast.FunctionDef(
            name=self.fresh(), args=lambda_expr(literal(None), *parameters).args,
            body=body, decorator_list=[], returns=None, type_comment=None,
            **type_parameters,
        )
        definition = ast.fix_missing_locations(ast.copy_location(definition, node))
        return call(self.native_function(self.definition_codes(definition)), *arguments)

    @staticmethod
    def qualified_name(enclosing, identifier):
        prefix = enclosing.qualname
        if not prefix or identifier in enclosing.bindings.globals:
            return identifier
        if enclosing.kind != "class":
            prefix += ".<locals>"
        return f"{prefix}.{identifier}"

    def function(self, node, enclosing):
        original_args = node.args
        all_parameters = parameters(original_args)
        is_lambda = isinstance(node, ast.Lambda)
        if self.prefer_native_scopes or (not is_lambda and node.name in self.inspected_names):
            self.unsupported(node, "function requires a native frame")
        if getattr(node, "type_params", None):
            self.unsupported(node, "type parameters on a function")
        if self.has_function_annotations(node):
            self.unsupported(node, "function annotations")

        arguments = copy.deepcopy(original_args)
        arguments.defaults = [self.expression(value, enclosing) for value in arguments.defaults]
        arguments.kw_defaults = [
            self.expression(value, enclosing) if value is not None else None
            for value in arguments.kw_defaults
        ]

        identifier = "<lambda>" if is_lambda else node.name
        qualname = self.qualified_name(enclosing, identifier)
        bindings = Bindings()
        bindings.locals.update(arg.arg for arg in all_parameters)
        if is_lambda:
            bindings.visit(node.body)
            doc = None
        else:
            for stmt in node.body:
                bindings.visit(stmt)
            doc, statements = self.docstring(node)
        bindings.locals.difference_update(bindings.globals, bindings.nonlocals)
        scope = Scope("function", self.fresh(), enclosing, qualname, bindings)

        if is_lambda:
            body = self.expression(node.body, scope)
        else:
            result = self.fresh()
            body = call(
                lambda_expr(
                    ast.IfExp(
                        test=is_(name(result), literal(None)), body=literal(None),
                        orelse=subscript(name(result), literal(0)),
                    ),
                    result,
                ),
                self.block(statements, scope),
            )

        frame = ast.Dict(
            keys=[literal(arg.arg) for arg in all_parameters],
            values=[name(arg.arg) for arg in all_parameters],
        )
        function = ast.Lambda(args=arguments, body=call(lambda_expr(body, scope.frame), frame))
        doc_value = literal(doc)
        if doc is not None:
            doc_value = ast.IfExp(test=self.doc_enabled(), body=doc_value, orelse=literal(None))
        return self.runtime("function", function, literal(identifier), literal(qualname), doc_value)

    def class_definition(self, node, enclosing):
        if self.prefer_native_scopes or node.name in self.inspected_names:
            self.unsupported(node, "class requires a native frame")
        if getattr(node, "type_params", None):
            self.unsupported(node, "type parameters on a class")
        for part in ast.walk(node):
            identifiers = []
            if isinstance(part, ast.Name):
                if part.id == "__class__":
                    self.unsupported(part, "implicit __class__ cell")
                identifiers = [part.id]
            elif isinstance(part, ast.Attribute):
                identifiers = [part.attr]
            elif isinstance(part, ast.arg):
                identifiers = [part.arg]
            elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                identifiers = [part.name]
            elif isinstance(part, ast.alias):
                identifiers = [part.asname or part.name.split(".")[0]]
            elif isinstance(part, (ast.Global, ast.Nonlocal)):
                identifiers = part.names
            elif isinstance(part, ast.Call) and isinstance(part.func, ast.Name):
                if part.func.id == "super" and not part.args and not part.keywords:
                    self.unsupported(part, "zero-argument super()")
            if any(identifier.startswith("__") and not identifier.endswith("__")
                   for identifier in identifiers):
                self.unsupported(part, "private name mangling in a class")

        qualname = self.qualified_name(enclosing, node.name)
        doc, statements = self.docstring(node)
        bindings = Bindings()
        for stmt in statements:
            bindings.visit(stmt)
        bindings.locals.difference_update(bindings.globals, bindings.nonlocals)
        scope = Scope("class", self.fresh(), enclosing, qualname, bindings)
        init = [
            self.runtime("bind", name(scope.frame), literal("__module__"),
                         self.runtime("global", literal("__name__"))),
            self.runtime("bind", name(scope.frame), literal("__qualname__"), literal(qualname)),
        ]
        if doc is not None:
            init.append(ast.IfExp(
                test=self.doc_enabled(), body=self.runtime(
                    "bind", name(scope.frame), literal("__doc__"), literal(doc),
                ),
                orelse=literal(None),
            ))
        types_module = call(self.builtin("__import__"), literal("types"))
        options = ast.Call(
            func=self.builtin("dict"), args=[],
            keywords=[ast.keyword(arg=kw.arg, value=self.expression(kw.value, enclosing))
                      for kw in node.keywords],
        )
        cls = call(
            attribute(types_module, "new_class"), literal(node.name),
            tuple_expr(*(self.expression(base, enclosing) for base in node.bases)),
            options, lambda_expr(sequence(*init, self.block(statements, scope)), scope.frame),
        )
        for decorator in reversed(node.decorator_list):
            cls = call(self.expression(decorator, enclosing), cls)
        return self.discard(self.set_name(node.name, cls, enclosing))

    @staticmethod
    def docstring(node):
        doc = ast.get_docstring(node, clean=False)
        return doc, node.body if doc is None else node.body[1:]

    @staticmethod
    def assign(target, value):
        # A one-item comprehension uses Python's own assignment and unpacking
        # rules, including the order of writes in a nested target.
        return ast.ListComp(
            elt=literal(None),
            generators=[ast.comprehension(
                target=target, iter=tuple_expr(value), ifs=[], is_async=0,
            )],
        )

    def set_name(self, identifier, value, scope):
        return self.runtime("bind", name(scope.owner(identifier).frame), literal(identifier), value)

    def discard(self, expression):
        return sequence(expression, literal(None))

    def index(self, node, scope):
        # Slice syntax is native inside brackets. Augmented assignment needs a
        # first-class index to share the same object between get and set.
        if isinstance(node, ast.Slice):
            return call(self.builtin("slice"), *(
                self.expression(part, scope) if part is not None else literal(None)
                for part in (node.lower, node.upper, node.step)
            ))
        if isinstance(node, ast.Tuple):
            return tuple_expr(*(self.index(item, scope) for item in node.elts))
        return self.expression(node, scope)

    def augmented(self, node, scope):
        target = node.target
        value = self.expression(node.value, scope)
        operation = attribute(self.runtime("operator"), AUGMENTED_OPERATORS[type(node.op)])
        if isinstance(target, ast.Name):
            current = self.expression(ast.copy_location(name(target.id), target), scope)
            return self.set_name(target.id, call(operation, current, value), scope)
        base = self.fresh()
        if isinstance(target, ast.Attribute):
            assignment = call(
                self.builtin("setattr"), name(base), literal(target.attr),
                call(operation, attribute(name(base), target.attr), value),
            )
            return call(lambda_expr(assignment, base), self.expression(target.value, scope))
        index = self.fresh()
        assignment = call(
            attribute(self.runtime("operator"), "setitem"),
            name(base), name(index), call(operation, subscript(name(base), name(index)), value),
        )
        return call(
            lambda_expr(assignment, base, index),
            self.expression(target.value, scope), self.index(target.slice, scope),
        )

    def delete(self, target, scope):
        if isinstance(target, ast.Name):
            owner = scope.owner(target.id)
            error = "UnboundLocalError" if owner is scope and owner.kind == "function" else "NameError"
            return self.runtime("delete", name(owner.frame), literal(target.id), self.builtin(error))
        if isinstance(target, ast.Attribute):
            return call(self.builtin("delattr"), self.expression(target.value, scope), literal(target.attr))
        if isinstance(target, ast.Subscript):
            return call(
                attribute(self.runtime("operator"), "delitem"),
                self.expression(target.value, scope), self.index(target.slice, scope),
            )
        return sequence(*(self.delete(item, scope) for item in target.elts), literal(None))

    def import_module(self, identifier, scope, fromlist=(), level=0):
        return call(
            self.builtin("__import__"), literal(identifier), name(self.symbol("module")),
            name(scope.frame), tuple_expr(*(literal(item) for item in fromlist)), literal(level),
        )

    def statement(self, node, scope):
        if scope.kind == "module" and isinstance(node, (ast.Try, ast.With)):
            return self.module_control(node, scope)
        if isinstance(node, (ast.Pass, ast.Global, ast.Nonlocal)):
            return literal(None)
        if isinstance(node, ast.Expr):
            return self.discard(self.expression(node.value, scope))
        if isinstance(node, ast.Assign):
            value = self.expression(node.value, scope)
            if len(node.targets) == 1:
                return self.discard(self.assign(self.expression(node.targets[0], scope), value))
            shared = self.fresh()
            assignments = [
                self.assign(self.expression(target, scope), name(shared)) for target in node.targets
            ]
            return call(lambda_expr(sequence(*assignments, literal(None)), shared), value)
        if isinstance(node, ast.AugAssign):
            return self.discard(self.augmented(node, scope))
        if isinstance(node, ast.Delete):
            return sequence(*(self.delete(target, scope) for target in node.targets), literal(None))
        if isinstance(node, ast.If):
            return ast.IfExp(
                test=self.expression(node.test, scope), body=self.block(node.body, scope),
                orelse=self.block(node.orelse, scope),
            )
        if isinstance(node, ast.While):
            step = ast.IfExp(
                test=self.expression(node.test, scope), body=self.block(node.body, scope),
                orelse=name(self.symbol("end")),
            )
            return self.runtime("loop", lambda_expr(step), lambda_expr(self.block(node.orelse, scope)))
        if isinstance(node, ast.For):
            return self.for_loop(node, scope)
        if isinstance(node, ast.Break):
            return name(self.symbol("break"))
        if isinstance(node, ast.Continue):
            return name(self.symbol("continue"))
        if isinstance(node, ast.Return):
            return tuple_expr(self.expression(node.value, scope) if node.value is not None else literal(None))
        if isinstance(node, ast.FunctionDef):
            function = self.function(node, scope)
            for decorator in reversed(node.decorator_list):
                function = call(self.expression(decorator, scope), function)
            return self.discard(self.set_name(node.name, function, scope))
        if isinstance(node, ast.ClassDef):
            return self.class_definition(node, scope)
        if isinstance(node, ast.Import):
            imports = [
                self.set_name(
                    alias.asname or alias.name.split(".")[0],
                    self.import_module(
                        alias.name, scope, ("__name__",) if alias.asname and "." in alias.name else ()
                    ),
                    scope,
                )
                for alias in node.names
            ]
            return sequence(*imports, literal(None))
        if isinstance(node, ast.ImportFrom):
            return self.from_import(node, scope)
        if isinstance(node, ast.Assert):
            valid = ast.BoolOp(
                op=ast.Or(), values=[
                    ast.UnaryOp(op=ast.Not(), operand=name("__debug__")),
                    self.expression(node.test, scope),
                ],
            )
            message = [] if node.msg is None else [self.expression(node.msg, scope)]
            return ast.IfExp(
                test=valid, body=literal(None),
                orelse=self.runtime("raise", call(self.builtin("AssertionError"), *message)),
            )
        if isinstance(node, ast.Raise):
            return self.raise_statement(node, scope)
        self.unsupported(node)

    def for_loop(self, node, scope):
        iterator, item = self.fresh(), self.fresh()
        end = name(self.symbol("end"))
        advance = ast.NamedExpr(
            target=name(item, ast.Store()), value=call(self.builtin("next"), name(iterator), end),
        )
        step = ast.IfExp(
            test=is_(advance, end), body=end,
            orelse=sequence(
                self.assign(self.expression(node.target, scope), name(item)),
                self.block(node.body, scope),
            ),
        )
        return call(
            lambda_expr(
                self.runtime("loop", lambda_expr(step), lambda_expr(self.block(node.orelse, scope))),
                iterator,
            ),
            call(self.builtin("iter"), self.expression(node.iter, scope)),
        )

    def from_import(self, node, scope):
        if any(alias.name == "*" for alias in node.names):
            self.unsupported(node, "wildcard import")
        module = self.fresh()
        imports = [
            self.set_name(
                alias.asname or alias.name, self.runtime("from", name(module), literal(alias.name)), scope,
            )
            for alias in node.names
        ]
        return call(
            lambda_expr(sequence(*imports, literal(None)), module),
            self.import_module(node.module or "", scope, [alias.name for alias in node.names], node.level),
        )

    def raise_statement(self, node, scope):
        if node.exc is None:
            sys_module = call(self.builtin("__import__"), literal("sys"))
            error = subscript(call(attribute(sys_module, "exc_info")), literal(1))
            active = self.fresh()
            return self.runtime(
                "raise", call(lambda_expr(
                    ast.IfExp(
                        test=is_(name(active), literal(None)),
                        body=call(self.builtin("RuntimeError"), literal("No active exception to reraise")),
                        orelse=name(active),
                    ),
                    active,
                ), error),
            )
        cause = [] if node.cause is None else [self.expression(node.cause, scope)]
        return self.runtime("raise", self.expression(node.exc, scope), *cause)

    def annotation_setup(self, annotations, scope):
        if not annotations.present:
            return []
        setup = []
        if annotations.deferred:
            codes = [
                next(code for code in shell.co_consts
                     if isinstance(code, CodeType) and code.co_name == "__annotate__")
                for shell in self.compile_fragment(annotations.deferred)
            ]
            setup.append(self.set_name("__annotate__", self.native_function(codes), scope))
        if sys.version_info >= (3, 14):
            conditional = call(self.builtin("set"))
            setup.append(self.set_name("__conditional_annotations__", conditional, scope))
        if not annotations.lazy:
            setup.append(call(
                attribute(name(scope.frame), "setdefault"), literal("__annotations__"),
                ast.Dict(keys=[], values=[]),
            ))
        return setup

    def render(self, steps, setup):
        body = self.runtime("run", tuple_expr(*(lambda_expr(step) for step in steps)))
        if setup:
            body = sequence(*setup, body)
        runtime = " ".join(line.strip() for line in RUNTIME.splitlines())
        runtime = runtime.replace("_l_", self.prefix)
        result = runtime.replace("BODY", ast.unparse(ast.fix_missing_locations(body)))
        if self.has_fragments:
            loader = " ".join(line.strip() for line in FRAGMENT_LOADER.splitlines())
            loader = loader.replace("== MAGIC", f"== {MAGIC_NUMBER!r}")
            result = f"(lambda {self.symbol('fragment')}: {result})({loader})"
        if len(result.splitlines()) != 1:
            raise SyntaxError("generated expression needs more than one line")
        compile(result, "<generated lambda code>", "exec", dont_inherit=True, optimize=0)
        return result + "\n"

    def locate_sensitive_names(self, tree):
        aliases = {
            node.asname: node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.alias) and node.asname
        }
        self.frame_names.update(
            alias for alias, original in aliases.items() if original in FRAME_OPERATIONS
        )
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            function = node.func
            if isinstance(function, ast.Name):
                inspector = aliases.get(function.id, function.id)
            elif isinstance(function, ast.Attribute):
                inspector = function.attr
            else:
                continue
            if inspector in SOURCE_INSPECTION:
                target = node.args[0]
                while isinstance(target, ast.Attribute):
                    target = target.value
                if isinstance(target, ast.Name):
                    self.inspected_names.add(target.id)

    def translate(self, tree):
        native_names = [node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)]
        native_names.extend(
            node.name for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler) and node.name
        )
        while any(identifier.startswith(self.prefix) for identifier in native_names):
            self.prefix += "_"
        self.locate_sensitive_names(tree)
        scope = Scope("module", self.symbol("module"))
        doc, statements = self.docstring(tree)
        tree.body = statements
        annotations = ModuleAnnotations(self.flags)
        tree = ast.fix_missing_locations(annotations.visit(tree))
        statements = tree.body
        setup = self.annotation_setup(annotations, scope)
        if doc is not None:
            setup.append(ast.IfExp(
                test=self.doc_enabled(), body=self.set_name("__doc__", literal(doc), scope),
                orelse=literal(None),
            ))
        steps = []
        for statement in statements:
            try:
                steps.append(self.step(statement, scope))
            except (RecursionError, ValueError):
                steps.append(self.native_statement(statement))
        try:
            return self.render(steps, setup)
        except (SyntaxError, RecursionError, ValueError):
            # A deeply nested direct expression can exceed the parser's
            # limits even when the original statement compiled successfully.
            for index, (statement, step) in enumerate(zip(statements, steps)):
                try:
                    self.render([step], setup)
                except (SyntaxError, RecursionError, ValueError):
                    steps[index] = self.native_statement(statement)
            return self.render(steps, setup)


def convert(source, filename="<input>", *, compiled=False):
    """Return one line of Python or raise SyntaxError with an input location."""
    code = compile(source, filename, "exec", dont_inherit=True, optimize=0)
    tree = ast.parse(source, filename=filename)
    return Compiler(source, filename, code.co_flags & FUTURE_FLAGS, compiled).translate(tree)


LEVELS = (1, 2, 3)

_OBFUSCATION_SCOPE_SENSITIVE = (
    ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
    ast.NamedExpr, ast.Yield, ast.YieldFrom, ast.Await, ast.JoinedStr,
)
_OBFUSCATION_FRAME_NAMES = {
    "__import__", "_getframe", "breakpoint", "currentframe", "dir", "eval",
    "exec", "globals", "locals", "super", "vars",
}


def _obfuscation_lambda(body, names, defaults=()):
    generated = lambda_expr(body, *names, defaults=defaults)
    generated._obfuscator_lambda = True
    return generated


class _AliasLoads(ast.NodeTransformer):
    def __init__(self, names):
        self.names = names

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Load) and node.id in self.names:
            return name(self.names[node.id])
        return node

    def visit_Lambda(self, node):
        # A nested function's defaults are evaluated in the surrounding scope.
        node.args = self.visit(node.args)
        return node

    def visit_JoinedStr(self, node):
        return node

    visit_TemplateStr = visit_JoinedStr


class _ObfuscationLayer(ast.NodeTransformer):
    def __init__(self, randomizer, names, level, *, encode=False):
        self.randomizer = randomizer
        self.names = names
        self.level = level
        self.remaining = level + 2
        self.encoded_dispatch = encode

    def fresh(self):
        while True:
            name = "_" + "".join(self.randomizer.choices("lI1O0", k=8))
            if name not in self.names:
                self.names.add(name)
                return name

    def choose(self, minimum=1, *, force=False):
        if self.level < minimum or self.remaining == 0:
            return False
        if not force and self.randomizer.randrange(3) == 0:
            return False
        self.remaining -= 1
        return True

    def visit(self, node):
        if not self.remaining or getattr(node, "_obfuscator_opaque", False):
            return node
        return super().visit(node)

    def visit_Lambda(self, node):
        if self.level < 2 or not self.remaining or getattr(node, "_obfuscator_lambda", False):
            return self.generic_visit(node)
        parameter_names = [parameter.arg for parameter in parameters(node.args)]
        aliases = {}
        if parameter_names:
            body_nodes = list(ast.walk(node.body))
            sensitive = any(
                isinstance(part, _OBFUSCATION_SCOPE_SENSITIVE)
                or type(part).__name__ == "TemplateStr"
                or isinstance(part, ast.Name) and part.id in _OBFUSCATION_FRAME_NAMES
                or isinstance(part, ast.Attribute) and part.attr in _OBFUSCATION_FRAME_NAMES
                for part in body_nodes
            )
            reads = {part.id for part in body_nodes if isinstance(part, ast.Name)}
            candidates = [parameter for parameter in parameter_names if parameter in reads]
            if candidates and not sensitive and self.choose(2):
                chosen = self.randomizer.sample(candidates, min(len(candidates), self.level - 1))
                aliases = {original: self.fresh() for original in chosen}
        node = self.generic_visit(node)
        if aliases:
            body = _AliasLoads(aliases).visit(node.body)
            defaults = (name(original) for original in aliases)
            node.body = call(_obfuscation_lambda(body, aliases.values(), defaults))
        return node

    def visit_JoinedStr(self, node):
        # Preserve interpolation syntax, including template expression text.
        return node

    visit_TemplateStr = visit_JoinedStr

    def visit_IfExp(self, node):
        selected = not getattr(node, "_obfuscator_changed", False) and self.choose()
        node = self.generic_visit(node)
        if selected:
            node = ast.IfExp(
                test=ast.UnaryOp(op=ast.Not(), operand=node.test),
                body=node.orelse, orelse=node.body,
            )
            node._obfuscator_changed = True
        return node

    def visit_BoolOp(self, node):
        selected = not getattr(node, "_obfuscator_changed", False) and self.choose()
        node = self.generic_visit(node)
        if selected:
            # A leading neutral Boolean leaves each source operand in its
            # original short-circuit position and preserves its result object.
            marker = self.randomizer.randrange(256, 65536)
            op = ast.Eq() if isinstance(node.op, ast.And) else ast.NotEq()
            check = ast.Compare(
                left=ast.Constant(marker), ops=[op], comparators=[ast.Constant(marker)],
            )
            node.values.insert(0, check)
            node._obfuscator_changed = True
        return node

    def visit_Attribute(self, node):
        selected = (
            isinstance(node.ctx, ast.Load) and not getattr(node, "_obfuscator_changed", False)
            and self.choose(2, force=self.encoded_dispatch)
        )
        node = self.generic_visit(node)
        if selected:
            return self.indirect(node, ("value",), node.attr)
        return node

    def visit_BinOp(self, node):
        # Leave constant expressions eligible for Python's own folding and
        # constant reuse. Dispatch only operators with a dynamic operand.
        selected = (
            self.level >= 2 and self.remaining and not getattr(node, "_obfuscator_changed", False)
            and any(isinstance(part, (ast.Name, ast.Call, ast.Attribute, ast.Subscript))
                    for part in ast.walk(node))
            and self.choose(2, force=self.encoded_dispatch)
        )
        node = self.generic_visit(node)
        if selected:
            return self.indirect(node, ("left", "right"), type(node.op).__name__)
        return node

    def indirect(self, operation, fields, label):
        arguments = [getattr(operation, field) for field in fields]
        parameters = [self.fresh() for _ in fields]
        for field, parameter in zip(fields, parameters):
            setattr(operation, field, name(parameter))
        operation._obfuscator_changed = True
        if not self.encoded_dispatch:
            return call(_obfuscation_lambda(operation, parameters), *arguments)

        # A single encoded dispatch per layer keeps the added runtime cost
        # bounded. The selected accessor still uses native Python semantics.
        self.encoded_dispatch = False
        key = self.fresh()
        encoded = label.encode("utf-8").hex()
        lookup_key = ast.parse(f"b''.__class__.fromhex({encoded!r}).decode()", mode="eval").body
        lookup_key._obfuscator_opaque = True
        accessor_parameters = [self.fresh() for _ in fields]
        accessor = _obfuscation_lambda(
            _AliasLoads(dict(zip(parameters, accessor_parameters))).visit(operation),
            accessor_parameters,
        )
        table = ast.Dict(keys=[name(key)], values=[accessor])
        dispatch = ast.Subscript(value=table, slice=name(key), ctx=ast.Load())
        body = call(dispatch, *(name(parameter) for parameter in parameters))
        return call(_obfuscation_lambda(body, [*parameters, key], (lookup_key,)), *arguments)

    def compose(self, expression, level):
        value = self.fresh()
        if level == 1:
            return call(_obfuscation_lambda(name(value), (value,)), expression)
        adapter, argument = self.fresh(), self.fresh()
        identity = _obfuscation_lambda(name(argument), (argument,))
        forward = call(name(adapter), name(value))
        if self.randomizer.randrange(2):
            closure = _obfuscation_lambda(_obfuscation_lambda(forward, (value,)), (adapter,))
            return call(call(closure, identity), expression)
        return call(_obfuscation_lambda(forward, (value, adapter), (identity,)), expression)


def obfuscate(expression, *, level=2, seed=None, filename="<expression>"):
    """Return one randomized line of Python for a valid input expression."""
    if level not in LEVELS:
        raise ValueError(f"obfuscation level must be one of {LEVELS}")
    compile(expression, filename, "eval", dont_inherit=True)
    tree = ast.parse(expression, filename=filename, mode="eval")
    names = {
        node.id if isinstance(node, ast.Name) else node.arg
        for node in ast.walk(tree) if isinstance(node, (ast.Name, ast.arg))
    }
    randomizer = random.Random(seed)
    original = ast.unparse(tree)
    result = None
    encoded = False
    for depth in range(1, level + 1):
        encode = level == 3 and depth >= 2 and not encoded
        layer = _ObfuscationLayer(randomizer, names, depth, encode=encode)
        tree = layer.visit(tree)
        encoded = encoded or (encode and not layer.encoded_dispatch)
        wrapped = ast.Expression(body=layer.compose(tree.body, level))
        try:
            candidate = ast.unparse(ast.fix_missing_locations(wrapped))
            compile(candidate, filename, "eval", dont_inherit=True)
        except (SyntaxError, ValueError, RecursionError):
            break
        if len(candidate.splitlines()) != 1:
            break
        result = candidate
    if result is not None:
        return result + "\n"
    for candidate in (original, expression.strip()):
        if len(candidate.splitlines()) == 1:
            try:
                compile(candidate, filename, "eval", dont_inherit=True)
            except SyntaxError:
                continue
            return candidate + "\n"
    raise SyntaxError("could not emit the expression on one line", (filename, 1, 1, None))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="input Python file")
    parser.add_argument("-o", "--output", type=Path, help="output file (default: standard output)")
    parser.add_argument("--compiled", action="store_true", help="keep function and class scopes native")
    parser.add_argument("--expression", action="store_true", help="obfuscate a single input expression")
    parser.add_argument(
        "--obfuscate", type=int, choices=LEVELS, metavar="LEVEL",
        help="obfuscation level from 1 to 3 (default in expression mode: 2)",
    )
    parser.add_argument("--seed", type=int, help="make the obfuscation reproducible")
    args = parser.parse_args(argv)
    if args.expression and args.compiled:
        parser.error("--expression and --compiled are mutually exclusive")
    if args.seed is not None and not (args.expression or args.obfuscate):
        parser.error("--seed requires --expression or --obfuscate")
    try:
        if args.output is not None and (
            args.source.resolve() == args.output.resolve()
            or (args.output.exists() and args.source.samefile(args.output))
        ):
            parser.error("input and output must be different files")
        with tokenize.open(args.source) as source_file:
            source = source_file.read()
        filename = str(args.source)
        if args.expression:
            generated = obfuscate(source, level=args.obfuscate or 2, seed=args.seed, filename=filename)
        else:
            generated = convert(source, filename, compiled=args.compiled)
            if args.obfuscate:
                generated = obfuscate(generated, level=args.obfuscate, seed=args.seed, filename=filename)
        if args.output is None:
            sys.stdout.write(generated)
        else:
            args.output.write_text(generated, encoding="utf-8")
    except SyntaxError as error:
        print(f"{error.filename or args.source}:{error.lineno or 1}:{error.offset or 1}: {error.msg}",
              file=sys.stderr)
        return 1
    except (OSError, UnicodeError, RecursionError) as error:
        print(f"{parser.prog}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
