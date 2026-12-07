import ast
from inspect import signature
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from lambdaize import LEVELS, obfuscate


SCRIPT = Path(__file__).with_name("lambdaize.py").resolve()


class ObfuscationTests(unittest.TestCase):
    def test_levels_generate_valid_single_line_expressions(self):
        source = "lambda n: n.real * 2 if n and n.real > 0 else -n"
        outputs = {level: obfuscate(source, level=level, seed=7) for level in LEVELS}
        self.assertEqual(len(set(outputs.values())), len(LEVELS))
        for generated in outputs.values():
            self.assertEqual(len(generated.splitlines()), 1)
            self.assertIsInstance(ast.parse(generated, mode="eval").body, ast.Call)
            self.assertNotEqual(generated.strip(), source)
        self.assertTrue(any(
            isinstance(node, ast.Attribute) and node.attr == "fromhex"
            for node in ast.walk(ast.parse(outputs[3], mode="eval"))
        ))
        self.assertEqual(eval(outputs[3])(3), 6)

    def test_random_output_and_seeded_reproducibility(self):
        source = "lambda x: x + 1"
        self.assertGreater(len({obfuscate(source) for _ in range(6)}), 1)
        self.assertEqual(obfuscate(source, seed=191), obfuscate(source, seed=191))
        self.assertNotEqual(obfuscate(source, seed=191), obfuscate(source, seed=192))

    def test_defaults_signatures_and_keywords(self):
        source = "lambda a, /, b=2, *args, step=3, **options: (a * b + step, args, options)"
        original = eval(source)
        for level in LEVELS:
            for seed in range(8):
                with self.subTest(level=level, seed=seed):
                    transformed = eval(obfuscate(source, level=level, seed=seed))
                    self.assertEqual(signature(transformed), signature(original))
                    self.assertEqual(transformed(5), original(5))
                    self.assertEqual(transformed(5, 6, 9, step=4, tag="ok"),
                                     original(5, 6, 9, step=4, tag="ok"))
                    self.assertEqual(transformed(5, b=6), original(5, b=6))

    def test_nested_lambdas_and_separate_evaluation_namespaces(self):
        source = "lambda x=outside: (lambda x=x * 2: (lambda y: x + y + offset))"
        for seed in range(8):
            with self.subTest(seed=seed):
                global_scope = {"offset": 3}
                local_scope = {"outside": 4}
                original = eval(source, global_scope, local_scope)
                transformed = eval(obfuscate(source, level=3, seed=seed), global_scope, local_scope)
                self.assertEqual(transformed()()(5), original()()(5))
                self.assertEqual(transformed(10)(6)(4), original(10)(6)(4))
                self.assertEqual(transformed()().__qualname__, original()().__qualname__)

    def test_walrus_assignments_and_comprehension_closures(self):
        source = (
            "lambda xs: ((total := 0), "
            "[(total := total + x) for x in xs], (lambda: total))"
        )
        original = eval(source)([2, 4, 8])
        for seed in range(8):
            result = eval(obfuscate(source, level=3, seed=seed))([2, 4, 8])
            self.assertEqual(result[:2], original[:2])
            self.assertEqual(result[2](), original[2]())

    def test_nested_boolean_operations_and_conditional_side_effects(self):
        source = 'lambda make: make("yes") if (make("a") and make("b")) or make("c") else make("no")'

        def execute(expression, values):
            events = []

            class Operand:
                def __init__(self, label, value):
                    self.label = label
                    self.value = value

                def __bool__(self):
                    events.append(("truth", self.label))
                    return self.value

            def make(label):
                events.append(("make", label))
                return Operand(label, values.get(label, True))

            return eval(expression)(make).label, events

        values = (
            {"a": False, "c": False},
            {"a": True, "b": False, "c": True},
            {"a": True, "b": True, "c": False},
        )
        for seed in range(12):
            generated = obfuscate(source, level=3, seed=seed)
            for value in values:
                self.assertEqual(execute(generated, value), execute(source, value))
        marker = object()
        other = object()
        for expression, expected in (("x and y", other), ("x or y", marker)):
            generated = obfuscate(f"lambda x, y: {expression}", level=3, seed=2)
            self.assertIs(eval(generated)(marker, other), expected)

    def test_reflected_operators_and_dynamic_attributes_keep_evaluation_order(self):
        source = 'lambda make: make("first").item + make("second").item'

        def execute(expression):
            events = []

            class Left:
                def __add__(self, right):
                    events.append("add")
                    return NotImplemented

            class Right:
                def __radd__(self, left):
                    events.append("radd")
                    return 42

            class Container:
                def __init__(self, label):
                    self.label = label

                def __getattr__(self, attribute):
                    events.append((self.label, attribute))
                    return Left() if self.label == "first" else Right()

            def make(label):
                events.append(("make", label))
                return Container(label)

            return eval(expression)(make), events

        for seed in range(8):
            with self.subTest(seed=seed):
                self.assertEqual(execute(obfuscate(source, level=3, seed=seed)), execute(source))

    def test_generators_exceptions_and_frame_builtins(self):
        for seed in range(8):
            generator = eval(obfuscate("lambda n: (yield n + 1)", level=3, seed=seed))(3)
            self.assertEqual(next(generator), 4)
            with self.assertRaises(StopIteration) as done:
                generator.send(5)
            self.assertEqual(done.exception.value, 5)
            frame = eval(obfuscate("lambda x: (x, locals()['x'])", level=3, seed=seed))
            self.assertEqual(frame(4), (4, 4))
            reciprocal = eval(obfuscate("lambda x: 1 / x", level=3, seed=seed))
            with self.assertRaises(ZeroDivisionError):
                reciprocal(0)

    def test_strings_and_f_string_debug_text(self):
        source = '''lambda x: ("naïve\\ntext", "\\ud800", f"{x +  2=}")'''
        transformed = eval(obfuscate(source, level=3, seed=10))
        self.assertEqual(transformed(5), eval(source)(5))
        source = 'lambda: "a" + "longer string"'
        transformed = eval(obfuscate(source, level=3, seed=10))
        self.assertIs(transformed(), transformed())

    @unittest.skipUnless(sys.version_info >= (3, 14), "requires template strings")
    def test_template_interpolation_keeps_its_expression_text(self):
        source = 'lambda x: t"result={x +  2}"'
        original = eval(source)(4).interpolations[0]
        transformed = eval(obfuscate(source, level=3, seed=2))(4).interpolations[0]
        self.assertEqual((transformed.expression, transformed.value), (original.expression, original.value))

    def test_validation(self):
        with self.assertRaises(ValueError):
            obfuscate("lambda: 1", level=4)
        with self.assertRaises(SyntaxError) as caught:
            obfuscate("lambda:", filename="sample.py")
        self.assertEqual(caught.exception.filename, "sample.py")


class ObfuscationCommandLineTests(unittest.TestCase):
    def run_python(self, *args, cwd, script=SCRIPT):
        return subprocess.run(
            [sys.executable, "-B", str(script), *map(str, args)],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_obfuscates_expression_file(self):
        with TemporaryDirectory() as directory:
            workspace = Path(directory)
            script = workspace / SCRIPT.name
            script.write_bytes(SCRIPT.read_bytes())
            source = workspace / "expression.py"
            source.write_text("lambda name: name.upper() + '!'", encoding="utf-8")
            result = self.run_python("--expression", "--seed", 3, source, cwd=workspace, script=script)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(eval(result.stdout)("hello"), "HELLO!")

    def test_obfuscates_converted_modules_on_both_paths(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "original.py"
            output = Path(directory) / "output.py"
            source.write_text("def calculate():\n    return 6 * 7\nprint(calculate())\n", encoding="utf-8")
            for mode in ([], ["--compiled"]):
                result = self.run_python(
                    *mode, "--obfuscate", 3, "--seed", 42, source, "-o", output, cwd=directory,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                generated = output.read_text(encoding="utf-8")
                self.assertEqual(len(generated.splitlines()), 1)
                self.assertEqual("'marshal'" in generated, bool(mode))
                executed = subprocess.run(
                    [sys.executable, "-B", str(output)],
                    cwd=directory, capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(executed.returncode, 0, executed.stderr)
                self.assertEqual(executed.stdout, "42\n")


if __name__ == "__main__":
    unittest.main()
