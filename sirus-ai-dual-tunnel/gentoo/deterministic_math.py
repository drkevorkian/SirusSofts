"""Bounded exact calculator for explicit arithmetic requests."""
import ast
from fractions import Fraction
import operator
import re

EXPRESSION = re.compile(r"[0-9.+*/() \t-]{1,128}")
DECIMAL = re.compile(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
OPS = {ast.Add:operator.add, ast.Sub:operator.sub, ast.Mult:operator.mul,
       ast.Div:operator.truediv}
UNARY = {ast.UAdd:operator.pos, ast.USub:operator.neg}


class CalculationError(ValueError):
    pass


def compute(expression):
    if type(expression) is not str or not EXPRESSION.fullmatch(expression):
        raise CalculationError("Use simple numbers, parentheses, and +, -, *, or /.")
    expression = expression.strip()
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError):
        raise CalculationError("Invalid arithmetic expression.") from None
    if sum(1 for _ in ast.walk(tree)) > 61:
        raise CalculationError("Arithmetic expression is too complex.")

    def ev(node, depth=0):
        if depth > 12:
            raise CalculationError("Arithmetic expression is too deeply nested.")
        if type(node) is ast.Constant:
            literal = ast.get_source_segment(expression, node)
            if not literal or not DECIMAL.fullmatch(literal) or len(literal.replace(".","")) > 18:
                raise CalculationError("Invalid or oversized number.")
            value = Fraction(literal)
        elif type(node) is ast.UnaryOp and type(node.op) in UNARY:
            value = UNARY[type(node.op)](ev(node.operand, depth+1))
        elif type(node) is ast.BinOp and type(node.op) in OPS:
            left, right = ev(node.left, depth+1), ev(node.right, depth+1)
            if type(node.op) is ast.Div and not right:
                raise CalculationError("Division by zero.")
            value = OPS[type(node.op)](left, right)
        else:
            raise CalculationError("Only basic arithmetic operations are supported.")
        if max(value.numerator.bit_length(),value.denominator.bit_length()) > 180:
            raise CalculationError("Arithmetic result exceeds the configured bound.")
        return value
    return ev(tree.body)


def explicit_answer(messages):
    """Only the latest user's explicit single-line command activates calculation."""
    if not isinstance(messages, list) or not messages or not isinstance(messages[-1], dict):
        return None
    last = messages[-1]
    text = last.get("content")
    if last.get("role") != "user" or not isinstance(text,str) or not text.startswith("calc:"):
        return None
    try:
        expression = text[5:]
        if "\r" in expression or "\n" in expression:
            raise CalculationError("Use a single-line arithmetic expression.")
        value = compute(expression.strip(" \t"))
        return f"Exact result: {value}"
    except CalculationError as exc:
        return f"Calculation not completed: {exc}"
