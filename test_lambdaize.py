import ast
from base64 import b85decode
from contextlib import redirect_stdout
from importlib.util import MAGIC_NUMBER
from io import StringIO
import marshal
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
import unittest
import zlib

from lambdaize import convert


SCRIPT = Path(__file__).with_name("lambdaize.py").resolve()


def output_of(program, *, optimize=0):
    output = StringIO()
    with redirect_stdout(output):
        exec(compile(program, "<test program>", "exec", optimize=optimize), {"__name__": "__main__"})
    return output.getvalue()


def embedded_fragments(generated):
    return [
        marshal.loads(zlib.decompress(b85decode(node.args[0].value)))[0]
        for node in ast.walk(ast.parse(generated))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id.endswith("_fragment")
    ]


class EquivalenceTests(unittest.TestCase):
    def assert_equivalent(self, source, *, optimize=0):
        source = dedent(source).lstrip("\n")
        generated = convert(source, "original.py")
        self.assertEqual(
            output_of(generated, optimize=optimize), output_of(source, optimize=optimize)
        )


class ConversionTests(EquivalenceTests):
    def test_generated_module_is_one_lambda_expression(self):
        generated = convert("def f(x):\n    return x * 2\nprint(f(4))\n")
        self.assertEqual(len(generated.splitlines()), 1)
        tree = ast.parse(generated)
        self.assertEqual(len(tree.body), 1)
        self.assertIsInstance(tree.body[0], ast.Expr)
        self.assertIsInstance(tree.body[0].value, ast.Call)
        self.assertIsInstance(tree.body[0].value.func, ast.Lambda)
        self.assertEqual([node for node in ast.walk(tree) if isinstance(node, ast.stmt)], tree.body)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                self.assertNotIn(node.id, {"exec", "eval", "compile"})
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotIn(node.value, {"exec", "eval", "compile", "marshal"})
        self.assertEqual(output_of(generated), "8\n")

    def test_multiline_strings_fit_on_one_line(self):
        source = dedent('''
            """First line of documentation.
            Second line of documentation."""
            text = """First line
            Second line"""
            print(__doc__, text, f"""Before {len(text)}
            After {text!r}""", sep="\\n")
        ''').lstrip("\n")
        generated = convert(source)
        self.assertEqual(len(generated.splitlines()), 1)
        self.assertEqual(output_of(generated), output_of(source))

    def test_empty_module_and_docstring(self):
        self.assertEqual(output_of(convert("# comment only\n")), "")
        self.assert_equivalent('''
            """Module documentation."""
            print(__doc__)
        ''')

    def test_functions_preserve_scope_signatures_and_decorator_order(self):
        self.assert_equivalent('''
            import inspect

            calls = 0

            def decorate(label):
                print("evaluate", label)
                def apply(function):
                    print("apply", label, function.__name__)
                    return function
                return apply

            def default():
                print("evaluate default")
                return 2

            @decorate("outer")
            @decorate("inner")
            def make(start=default(), /, *args, step=1, **options):
                """Factory documentation."""
                count = start
                def advance(times):
                    global calls
                    nonlocal count
                    if times == 0:
                        return count, calls
                    count += step
                    calls += 1
                    return advance(times - 1)
                print(args, options)
                return advance

            print(inspect.signature(make), make.__doc__)
            first = make(3, "extra", step=2, flag=True)
            second = make()
            print(first.__qualname__, first(2), second(1), first(1))
        ''')

    def test_loops_and_control_flow(self):
        self.assert_equivalent('''
            def visit():
                for outer in range(3):
                    for inner in range(4):
                        if inner == 0:
                            continue
                        if outer == 2:
                            return (outer, inner)
                        if inner == 2 and outer == 0:
                            break
                        print(outer, inner)
                    else:
                        print("inner else", outer)
                else:
                    print("outer else")
            print(visit())

            current = 0
            while current < 3000:
                current += 1
                if current % 2:
                    continue
            else:
                print(current)

            iterable = iter([1, 2, 3])
            for value in iterable:
                print(value)
                break
            print(next(iterable))
            for value in []:
                pass
            else:
                print("empty")
        ''')

    def test_assignment_unpacking_and_augmented_subscript_evaluation_order(self):
        self.assert_equivalent('''
            data = [0, 1, 2, 3, 4]
            def receiver():
                print("receiver")
                return data
            def index():
                print("index")
                return 1
            def increment():
                print("increment")
                return [8, 9]
            receiver()[index():3] += increment()
            first, *middle, (last, other) = 1, 2, 3, (4, 5)
            left = right = data
            count = 0
            print(first, middle, last, other, left is right, (count := count + 1))
            del data[::2], count
            print(data, "count" in globals())
        ''')

    def test_comprehensions_and_generator_expressions(self):
        self.assert_equivalent('''
            item = 9
            callbacks = [lambda: item for item in range(3)]
            print([callback() for callback in callbacks], item)
            print({item: item * 2 for item in range(4) if item % 2})
            print(sorted({other for item in range(4) for other in range(item)}))
            values = [1, 2]
            multiple = 3
            generated = (item * multiple for item in values)
            multiple = 5
            values = [9]
            print(next(generated), list(generated))
            print(f"{[item ** 2 for item in range(4)]=}")
        ''')

    def test_classes_metaclasses_and_decorators(self):
        self.assert_equivalent('''
            def add_tag(cls):
                cls.tag = "decorated"
                return cls

            class Meta(type):
                @classmethod
                def __prepare__(mcls, name, bases):
                    return {"seed": 3}

            def factory(scale):
                @add_tag
                class Base(metaclass=Meta):
                    """Base documentation."""
                    values = [number for number in range(seed)]
                    def size(self):
                        return len(self.values) * scale

                class Child(Base):
                    def size(self):
                        return super(Child, self).size() + 1
                return Base, Child

            base, child = factory(2)
            print(base.__doc__, child.tag, child().size(), child.size.__qualname__)
        ''')

    def test_imports_and_user_names_do_not_interfere_with_runtime(self):
        self.assert_equivalent('''
            import xml.etree.ElementTree as element_tree
            from xml.etree import ElementTree
            from math import floor as round_down
            import xml.etree

            def f(_l_module):
                return round_down(_l_module)
            globals = 9
            print(f(2.5), element_tree is ElementTree is xml.etree.ElementTree, globals)
        ''')

    def test_exceptions_preserve_types_and_explicit_causes(self):
        cases = [
            ("raise KeyError('missing') from ValueError('bad')", KeyError, ValueError),
            ("for value in (1,):\n    raise StopIteration(8)", StopIteration, None),
            ("while True:\n    raise StopIteration(9)", StopIteration, None),
            ("assert False, 'failed'", AssertionError, None),
            ("from math import missing_from_module", ImportError, None),
            ("print(unknown_binding)", NameError, None),
            ("def f():\n    print(x)\n    x = 1\nf()", UnboundLocalError, None),
            (
                "def outer():\n    x = 1\n    def inner():\n        return x\n"
                "    del x\n    return inner()\nouter()",
                NameError,
                None,
            ),
        ]
        for source, exception, cause in cases:
            with self.subTest(source=source):
                with self.assertRaises(exception) as original:
                    output_of(source)
                with self.assertRaises(exception) as translated:
                    output_of(convert(source))
                self.assertIs(type(translated.exception), type(original.exception))
                if cause is None:
                    self.assertIsNone(translated.exception.__cause__)
                else:
                    self.assertIs(type(translated.exception.__cause__), cause)
                    self.assertEqual(translated.exception.__cause__.args, original.exception.__cause__.args)
                if exception in (KeyError, StopIteration, AssertionError):
                    self.assertEqual(translated.exception.args, original.exception.args)

    def test_assertions_respect_optimization(self):
        source = "assert False, print('assert expression ran')\nprint('ok')\n"
        self.assertEqual(output_of(convert(source), optimize=1), "ok\n")

    def test_invalid_python_reports_the_source_location(self):
        with self.assertRaises(SyntaxError) as caught:
            convert("return 3\n", "invalid.py")
        error = caught.exception
        self.assertEqual((error.filename, error.lineno), ("invalid.py", 1))


class CompiledConversionTests(EquivalenceTests):
    def test_compiled_output_is_one_lambda_expression(self):
        generated = convert("try:\n    print('ok')\nfinally:\n    print('done')\n")
        self.assertEqual(len(generated.splitlines()), 1)
        tree = ast.parse(generated)
        self.assertEqual([node for node in ast.walk(tree) if isinstance(node, ast.stmt)], tree.body)
        self.assertEqual(len(tree.body), 1)
        self.assertIsInstance(tree.body[0].value.func, ast.Lambda)
        self.assertEqual(output_of(generated), "ok\ndone\n")

    def test_try_encodes_control_flow_and_keeps_suites_visible(self):
        source = dedent('''
            print("before outer")
            try:
                print("inside try")
                raise ValueError("the error")
            except ValueError as error:
                print("inside handler", str(error))
            finally:
                print("inside finally")
            print("after outer", "error" in globals())
        ''').lstrip()
        generated = convert(source)
        fragments = embedded_fragments(generated)
        self.assertEqual(len(fragments), 1)
        for text in ("before outer", "inside try", "inside handler", "inside finally", "after outer"):
            self.assertIn(repr(text), generated)
            self.assertNotIn(text, fragments[0].co_consts)
        self.assertEqual(output_of(generated), output_of(source))

    def test_native_fragment_expands_to_owning_loop_for_break(self):
        source = dedent('''
            print("before loop")
            for value in (1, 2, 3):
                try:
                    if value == 2:
                        break
                finally:
                    print(value)
            print("after loop")
        ''').lstrip()
        generated = convert(source)
        fragments = embedded_fragments(generated)
        self.assertEqual(len(fragments), 1)
        self.assertEqual(fragments[0].co_name, "<module>")
        self.assertNotIn("before loop", fragments[0].co_consts)
        self.assertNotIn("after loop", fragments[0].co_consts)
        self.assertEqual(output_of(generated), output_of(source))

    def test_with_keeps_manager_expressions_and_suite_visible(self):
        source = dedent('''
            from contextlib import nullcontext, suppress
            data = {}
            with nullcontext("manager value") as data["target"], suppress(KeyError):
                print("inside with", data)
                raise KeyError("suppressed")
            print("after with", data)
        ''').lstrip()
        generated = convert(source)
        self.assertEqual(len(embedded_fragments(generated)), 1)
        for text in ("manager value", "target", "inside with", "after with"):
            self.assertIn(repr(text), generated)
        self.assertEqual(output_of(generated), output_of(source))

    def test_only_generator_body_is_embedded_and_definitions_are_fresh(self):
        source = dedent('''
            def decorate(label):
                print(label)
                return lambda fn: fn
            for value in (1, 2):
                @decorate("decorator stays visible")
                def generate(arg="default stays visible", *, suffix=value):
                    yield arg, suffix, "body is compiled"
                if value == 1:
                    first = generate
            print(first is generate, next(first()), next(generate()))
        ''').lstrip()
        generated = convert(source)
        fragments = embedded_fragments(generated)
        self.assertEqual([fragment.co_name for fragment in fragments], ["generate"])
        self.assertIn("'decorator stays visible'", generated)
        self.assertIn("'default stays visible'", generated)
        self.assertNotIn("'body is compiled'", generated)
        self.assertIn("body is compiled", fragments[0].co_consts)
        self.assertEqual(output_of(generated), output_of(source))

    def test_context_manager_and_exception_handlers(self):
        self.assert_equivalent('''
            from contextlib import contextmanager, suppress

            @contextmanager
            def managed(value):
                print("enter", value)
                try:
                    yield value
                finally:
                    print("exit", value)

            def run():
                try:
                    with managed(3) as value, suppress(KeyError):
                        if value == 3:
                            raise KeyError("suppressed")
                except KeyError:
                    print("unreachable")
                else:
                    return "ok"
                finally:
                    print("cleanup")
            print(run())
        ''')

    def test_async_context_iteration_and_comprehension(self):
        self.assert_equivalent('''
            import asyncio
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def managed():
                print("enter")
                try:
                    yield 3
                finally:
                    print("exit")

            async def generate(limit):
                for number in range(limit):
                    await asyncio.sleep(0)
                    yield number

            async def run():
                async with managed() as limit:
                    async for number in generate(limit):
                        print(number)
                    print([number ** 2 async for number in generate(limit)])
            asyncio.run(run())
        ''')

    def test_generator_send_and_yield_from(self):
        self.assert_equivalent('''
            def inner():
                sent = yield 1
                yield sent
                return 8
            def outer():
                result = yield from inner()
                yield result
            sequence = outer()
            print(next(sequence), sequence.send(5), list(sequence))
        ''')

    def test_pattern_matching_and_comprehension_assignments(self):
        self.assert_equivalent('''
            def describe(value):
                match value:
                    case {"coordinates": [x, y]} if x == y:
                        return x
                    case _:
                        return None
            values = [(last := x * 2) for x in range(4)]
            print(values, last, describe({"coordinates": [2, 2]}), describe({}))
        ''')

    def test_annotations_and_future_import(self):
        self.assert_equivalent('''
            from __future__ import annotations

            count: int = 3
            def make() -> FutureClass:
                return FutureClass()
            class FutureClass:
                values: list[int]
            print(__annotations__, make.__annotations__, make().__class__.__annotations__)
        ''')

    @unittest.skipUnless(sys.version_info >= (3, 14), "requires lazy module annotations")
    def test_lazy_annotations_share_state_across_fragments(self):
        source = dedent('''
            first: int = 1
            with __import__("contextlib").nullcontext():
                second: str
                if False:
                    absent: float
            third: bytes
            print(__annotate__(1))
        ''').lstrip()
        generated = convert(source)
        fragments = embedded_fragments(generated)
        self.assertEqual(len(fragments), 2)
        self.assertIn("__annotate__", [fragment.co_name for fragment in fragments])
        self.assertEqual(output_of(generated), output_of(source))

    def test_future_and_comprehension_assignments_need_no_payload(self):
        source = dedent('''
            from __future__ import annotations
            value: int = 2
            def collect():
                print([(last := item + value) for item in (1, 2)])
                return last
            print(collect(), __annotations__)
        ''').lstrip()
        generated = convert(source)
        self.assertFalse(embedded_fragments(generated))
        self.assertEqual(output_of(generated), output_of(source))

    def test_wildcard_import(self):
        self.assert_equivalent('''
            from math import *
            print(floor(pi))
        ''')

    def test_private_names_and_implicit_class_cells(self):
        self.assert_equivalent('''
            class Base:
                __value = 7
                def read(self):
                    return self.__value, __class__.__name__
            class Derived(Base):
                def read(self):
                    return super().read(), __class__.__name__
            print(Derived().read())
        ''')

    @unittest.skipUnless(sys.version_info >= (3, 11), "requires exception groups")
    def test_exception_groups(self):
        self.assert_equivalent('''
            try:
                raise ExceptionGroup("group", [ValueError("one"), KeyError("two")])
            except* ValueError as group:
                print(group.exceptions[0])
            except* KeyError as group:
                print(group.exceptions[0])
        ''')

    @unittest.skipUnless(sys.version_info >= (3, 12), "requires type parameters")
    def test_type_aliases_and_parameters(self):
        self.assert_equivalent('''
            type Pair[T] = tuple[T, T]
            def identity[T](value: T) -> T:
                return value
            print(Pair[int], identity(42), identity.__type_params__)
        ''')

    @unittest.skipUnless(sys.version_info >= (3, 14), "requires template strings")
    def test_template_strings(self):
        self.assert_equivalent('''
            name = "world"
            template = t"Hello {name!s}"
            print(template.strings, template.interpolations[0].value)
        ''')

    def test_frame_operations_see_original_local_variables(self):
        self.assert_equivalent('''
            from sys import _getframe as current

            def function():
                value = 5
                print(locals()["value"], vars()["value"], "value" in dir())
                print(eval("value * 2"))
                exec("print(value + 1)")
                print(current().f_code.co_name)

            print(locals() is globals())
            function()
        ''')

    def test_forced_compilation_supports_indirect_frame_operations(self):
        source = 'import builtins\ninspect_locals = getattr(builtins, "locals")\n'
        source += 'def function(x):\n    return inspect_locals()["x"]\nprint(function(4))\n'
        self.assertEqual(output_of(convert(source, compiled=True)), output_of(source))

    def test_deep_translation_falls_back_only_for_the_deep_statement(self):
        depth = 90
        source = 'print("shallow")\n'
        source += "".join("    " * indent + "if True:\n" for indent in range(depth))
        source += "    " * depth + 'print("deep")\n'
        generated = convert(source)
        self.assertEqual(len(embedded_fragments(generated)), 1)
        self.assertIn("'shallow'", generated)
        self.assertEqual(output_of(generated), "shallow\ndeep\n")

    def test_incompatible_bytecode_has_a_clear_error(self):
        generated = convert("def fn():\n    yield 1\n")
        generated = generated.replace(repr(MAGIC_NUMBER), "b'incompatible'")
        with self.assertRaisesRegex(RuntimeError, "requires the Python bytecode version"):
            output_of(generated)


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name)
        self.source = self.workspace / "input.py"
        self.generated = self.workspace / "output.py"

    def run_python(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", *map(str, args)],
            cwd=self.workspace,
            capture_output=True,
            encoding="utf-8",
            timeout=10,
        )

    def test_stdout_and_output_file_support_encoded_input(self):
        self.source.write_bytes(
            ("# coding: latin-1\nfrom pathlib import Path\n"
             "Path('ran.txt').write_text('ran')\nprint('café')\n").encode("latin-1")
        )
        stdout = self.run_python(SCRIPT, self.source)
        saved = self.run_python(SCRIPT, self.source, "--output", self.generated)
        self.assertEqual(stdout.returncode, 0, stdout.stderr)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        self.assertEqual(len(stdout.stdout.splitlines()), 1)
        self.assertEqual(self.generated.read_text(encoding="utf-8"), stdout.stdout)
        self.assertEqual(saved.stdout, "")
        self.assertFalse((self.workspace / "ran.txt").exists())

        executed = self.run_python(self.generated)
        self.assertEqual(executed.returncode, 0, executed.stderr)
        self.assertEqual(executed.stdout, "café\n")
        self.assertTrue((self.workspace / "ran.txt").is_file())

    def test_relative_imports_work_when_generated_file_runs_as_module(self):
        package = self.workspace / "example_pkg"
        package.mkdir()
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "values.py").write_text("value = 42\n", encoding="utf-8")
        self.source.write_text("from .values import value as alias\nprint(alias)\n", encoding="utf-8")
        saved = self.run_python(SCRIPT, self.source, "-o", package / "generated.py")
        self.assertEqual(saved.returncode, 0, saved.stderr)
        executed = self.run_python("-m", "example_pkg.generated")
        self.assertEqual(executed.returncode, 0, executed.stderr)
        self.assertEqual(executed.stdout, "42\n")

    def test_rejected_input_preserves_existing_output(self):
        self.source.write_text("return 3\n", encoding="utf-8")
        self.generated.write_text("existing output\n", encoding="utf-8")
        result = self.run_python(SCRIPT, self.source, "-o", self.generated)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn(f"{self.source}:1:1:", result.stderr)
        self.assertIn("return", result.stderr)
        self.assertEqual(self.generated.read_text(encoding="utf-8"), "existing output\n")

    def test_compiled_output_runs_without_the_source_and_respects_optimization(self):
        self.source.write_text(
            '"""module doc"""\ndef fn():\n    """function doc"""\n'
            '    assert False, "assert active"\n'
            'print(__debug__, __doc__, fn.__doc__)\nfn()\n',
            encoding="utf-8",
        )
        saved = self.run_python(SCRIPT, "--compiled", self.source, "-o", self.generated)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        self.source.unlink()
        default = self.run_python(self.generated)
        optimized = self.run_python("-O", self.generated)
        no_docs = self.run_python("-OO", self.generated)
        self.assertEqual(default.returncode, 1)
        self.assertEqual(default.stdout, "True module doc function doc\n")
        self.assertIn("AssertionError: assert active", default.stderr)
        self.assertEqual(optimized.returncode, 0, optimized.stderr)
        self.assertEqual(optimized.stdout, "False module doc function doc\n")
        self.assertEqual(no_docs.returncode, 0, no_docs.stderr)
        self.assertEqual(no_docs.stdout, "False None None\n")

    def test_source_inspection_uses_original_function_location(self):
        self.source.write_text(
            "from inspect import getsource as read_source\n"
            "def square(value):\n"
            "    return value * value\n"
            "print(read_source(square).strip())\n",
            encoding="utf-8",
        )
        saved = self.run_python(SCRIPT, self.source, "-o", self.generated)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        executed = self.run_python(self.generated)
        self.assertEqual(executed.returncode, 0, executed.stderr)
        self.assertEqual(executed.stdout, "def square(value):\n    return value * value\n")

    def test_rejects_overwriting_input(self):
        self.source.write_text("print('keep')\n", encoding="utf-8")
        result = self.run_python(SCRIPT, self.source, "-o", self.source)
        self.assertEqual(result.returncode, 2)
        self.assertIn("input and output must be different files", result.stderr)
        self.assertEqual(self.source.read_text(encoding="utf-8"), "print('keep')\n")


if __name__ == "__main__":
    unittest.main()
