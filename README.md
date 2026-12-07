# Lambdaize

`lambdaize.py` converts a Python source file into a one-line program whose top-level expression is a lambda call. It translates ordinary code directly and embeds bytecode only for individual fragments that need native Python semantics. The converter requires Python 3.10 or later.

## Usage

```sh
python3 lambdaize.py input.py -o output.py
python3 output.py
```

Omit `-o` to write the generated source to standard output. Use `--compiled` to keep function and class scopes native. The converter reads source encoding declarations and reports syntax errors with the input filename, line, and column. The input code runs when you execute the generated file.

From Python, call `lambdaize.convert(source, filename="<input>")` to get the generated source as a string. Pass `compiled=True` to keep function and class scopes native. Invalid Python syntax raises `SyntaxError`.

## Lambda obfuscation

Use `--expression` for a file containing a single Python expression, such as `lambda x: x.real * 2 if x else 0`. Use `--obfuscate` without `--expression` to obfuscate the one-line output of module conversion.

```sh
python3 lambdaize.py --expression --obfuscate 3 expression.py
python3 lambdaize.py --obfuscate 2 --seed 42 input.py -o output.py
```

Expression mode defaults to level 2. Each run selects a new combination of names and rewrites. Set `--seed` for reproducible output with the same input and Python version. The Python API is `lambdaize.obfuscate(expression, level=2, seed=None)`.

| Level | Techniques |
| --- | --- |
| 1 | Adds a nested lambda wrapper and rewrites selected Boolean and conditional expressions. |
| 2 | Adds another AST pass, composes lambdas through a closure or a default argument, and can use local aliases, indirect attribute lookup, and indirect arithmetic operators. |
| 3 | Adds a third pass and can dispatch an attribute or operator through a hex-encoded string key. |

The obfuscator uses Python 3.10+ and supports the expression syntax of the Python version running it. It keeps public parameter names and defaults intact and leaves string literals available for Python's normal constant reuse. It bounds the number of rewrites per pass and skips scope-moving rewrites around constructs such as assignment expressions, comprehensions, and nested lambdas. The generated expression can add calls and stack frames, so tracebacks, profiling, code-object inspection, and code that inspects a caller's frame can observe differences. Very deeply nested expressions can receive fewer rewrites if a later pass reaches Python's parser limits.

## Tests

Run the standard-library test suite from the project directory.

```sh
python3 -m unittest -v
```

## Supported syntax

| Area | Features |
| --- | --- |
| Expressions | Literals, arithmetic and comparisons, Boolean operators, conditional expressions, calls, attribute access, slicing, f-strings, template strings, comprehensions, and generator expressions |
| Bindings | Assignment, unpacking, deletion, annotated assignments, assignment expressions in comprehensions, and type aliases |
| Control flow | Conditionals, loops, pattern matching, assertions, exceptions, and context managers |
| Functions | Closures, recursion, decorators, annotations, type parameters, generators, coroutines, asynchronous context managers, and asynchronous iteration |
| Classes | Methods, inheritance, decorators, metaclasses, private name mangling, the implicit `__class__` cell, and zero-argument `super()` |
| Imports | Ordinary, relative, wildcard, and future imports. Relative imports require the generated file to run in the corresponding package context. |

Language features follow the converter's Python version. For example, type aliases with the `type` statement require Python 3.12 and template strings require Python 3.14.

## How the output runs

Direct translation rewrites statements as lambda calls and keeps ordinary expressions in Python syntax. When a construct needs native Python semantics, the converter compiles a fragment and runs it against the same module namespace as the translated code. For example, a generator can embed just its body while its defaults, decorators, and name binding remain visible. A module-level `try` or `with` can embed only the exception or context-manager control flow while its suites remain visible. A fragment may expand to the enclosing function, class, or loop when the construct depends on that scope. Deeply nested statements can also use fragments to stay within Python's parser limits.

Use `--compiled` when a function reaches frame-sensitive operations indirectly, such as through a helper in another module. Output with embedded fragments requires a compatible Python bytecode version. Run it with the same Python version used for conversion. The output uses the generated file's path for `__file__` and adds lambda caller frames. Direct translation also changes source line numbers and can change exception messages. Embedded function bodies preserve their original code locations, and inspection can still require the original source file.
