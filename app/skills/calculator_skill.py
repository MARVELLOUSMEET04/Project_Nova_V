import ast
import operator


class CalculatorSkill:
    """Evaluate basic arithmetic without executing arbitrary Python code."""

    _binary_operators = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
    }
    _unary_operators = {ast.UAdd: operator.pos, ast.USub: operator.neg}

    def execute(self, expression: str) -> str:
        """Return the result of a numeric arithmetic expression."""
        if len(expression) > 200:
            raise ValueError("That calculation is too long.")

        try:
            tree = ast.parse(expression, mode="eval")
            result = self._evaluate(tree.body)
        except (SyntaxError, TypeError, ValueError, ZeroDivisionError, OverflowError) as error:
            raise ValueError("I couldn't calculate that expression.") from error

        return str(result)

    def _evaluate(self, node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value

        if isinstance(node, ast.BinOp):
            operation = self._binary_operators.get(type(node.op))
            if operation is None:
                raise ValueError("Unsupported operator.")
            left = self._evaluate(node.left)
            right = self._evaluate(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError("That exponent is too large.")
            return operation(left, right)

        if isinstance(node, ast.UnaryOp):
            operation = self._unary_operators.get(type(node.op))
            if operation is None:
                raise ValueError("Unsupported operator.")
            return operation(self._evaluate(node.operand))

        raise ValueError("Only numeric arithmetic is supported.")
