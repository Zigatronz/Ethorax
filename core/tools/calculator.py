from __future__ import annotations
import ast
import math
import operator
import re
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

Number = Union[int, float]


def _safe_cbrt(x: Number) -> float:
    if hasattr(math, "cbrt"):
        return float(math.cbrt(x))
    val = float(x)
    return math.copysign(abs(val) ** (1.0 / 3.0), val)


def _safe_exp2(x: Number) -> float:
    if hasattr(math, "exp2"):
        return float(math.exp2(x))
    return float(2.0 ** float(x))


def _safe_factorial(n: Number) -> int:
    if isinstance(n, bool) or (isinstance(n, float) and not n.is_integer()):
        raise ValueError("factorial() requires an integer argument")
    iv = int(n)
    if iv < 0:
        raise ValueError("factorial() not defined for negative values")
    if iv > 1000:
        raise ValueError("factorial() argument exceeds safety limit (1000)")
    return math.factorial(iv)


def _safe_pow(base: Number, exp: Number) -> Number:
    if abs(float(exp)) > 1000 and abs(float(base)) > 1.0:
        raise ValueError("Exponent exceeds safety limit")
    return base ** exp


def _safe_lcm(*args: Number) -> int:
    ints = [int(a) for a in args]
    if hasattr(math, "lcm"):
        return math.lcm(*ints)
    if not ints:
        return 1
    res = abs(ints[0])
    for val in ints[1:]:
        g = math.gcd(res, abs(val))
        res = 0 if g == 0 else abs(res * val) // g
    return res


def _safe_gcd(*args: Number) -> int:
    ints = [int(a) for a in args]
    return math.gcd(*ints)


def _safe_comb(n: Number, k: Number) -> int:
    return math.comb(int(n), int(k))


def _safe_perm(n: Number, k: Optional[Number] = None) -> int:
    return math.perm(int(n)) if k is None else math.perm(int(n), int(k))


ALLOWED_CONSTANTS: Dict[str, Number] = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
    "inf": math.inf,
}

ALLOWED_FUNCTIONS: Dict[str, Callable[..., Any]] = {
    "pow": _safe_pow,
    "sqrt": math.sqrt,
    "cbrt": _safe_cbrt,
    "exp": math.exp,
    "exp2": _safe_exp2,
    "log": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "hypot": math.hypot,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "atan2": math.atan2,
    "degrees": math.degrees,
    "radians": math.radians,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "trunc": math.trunc,
    "copysign": math.copysign,
    "gcd": _safe_gcd,
    "lcm": _safe_lcm,
    "factorial": _safe_factorial,
    "comb": _safe_comb,
    "perm": _safe_perm,
    "min": min,
    "max": max,
    "sum": sum,
}

_BINARY_OPS: Dict[type, Callable[[Number, Number], Number]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: _safe_pow,
}

_UNARY_OPS: Dict[type, Callable[[Number], Number]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$")


def _normalize_number(val: Any) -> Number:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"Expression did not evaluate to a number: {val!r}")
    if isinstance(val, float) and val == 0.0:
        return 0.0
    return val


def _eval_ast_node(node: ast.AST, env: Dict[str, Number]) -> Number:
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body, env)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        raise ValueError(f"Unsupported constant: {node.value!r}")

    if isinstance(node, ast.Name):
        ident = node.id
        if ident in env:
            return env[ident]
        if ident in ALLOWED_CONSTANTS:
            return ALLOWED_CONSTANTS[ident]
        raise ValueError(f"Unknown variable or constant: '{ident}'")

    if isinstance(node, ast.UnaryOp):
        op_fn = _UNARY_OPS.get(type(node.op))
        if op_fn is None:
            raise ValueError(f"Unsupported unary operator: {type(node.op).__name__}")
        return _normalize_number(op_fn(_eval_ast_node(node.operand, env)))

    if isinstance(node, ast.BinOp):
        op_fn = _BINARY_OPS.get(type(node.op))
        if op_fn is None:
            raise ValueError(f"Unsupported operator: {type(node.op).__name__}")
        left = _eval_ast_node(node.left, env)
        right = _eval_ast_node(node.right, env)
        return _normalize_number(op_fn(left, right))

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("Only direct math function calls are allowed")
        func_name = node.func.id
        fn = ALLOWED_FUNCTIONS.get(func_name)
        if fn is None:
            raise ValueError(f"Unsupported function: '{func_name}'")
        if node.keywords:
            raise ValueError(f"Keyword arguments are not supported in '{func_name}()'")
        args: List[Any] = []
        for arg in node.args:
            if isinstance(arg, (ast.List, ast.Tuple)):
                args.append([_eval_ast_node(elt, env) for elt in arg.elts])
            else:
                args.append(_eval_ast_node(arg, env))
        return _normalize_number(fn(*args))

    raise ValueError(f"Unsupported expression syntax: {type(node).__name__}")


def _evaluate_expression(expr: str, env: Dict[str, Number]) -> Number:
    cleaned = str(expr or "").strip()
    if not cleaned:
        raise ValueError("Empty expression")
    # Treat caret '^' as exponentiation for natural math formulas
    normalized = cleaned.replace("^", "**")
    tree = ast.parse(normalized, mode="eval")
    return _eval_ast_node(tree, env)


def run_calculator(arguments: Dict[str, Any]) -> Dict[str, Any]:
    raw_vars = arguments.get("vars") or arguments.get("variables") or {}
    env: Dict[str, Number] = {}
    if isinstance(raw_vars, dict):
        for k, v in raw_vars.items():
            var_name = str(k or "").strip()
            if not var_name or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", var_name):
                return {"status": "error", "message": f"Invalid variable name: '{var_name}'"}
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                env[var_name] = v
            elif isinstance(v, str):
                try:
                    env[var_name] = _evaluate_expression(v, env)
                except Exception as exc:
                    return {
                        "status": "error",
                        "message": f"Failed to evaluate initial variable '{var_name}' = '{v}': {exc}",
                    }
            else:
                return {"status": "error", "message": f"Variable '{var_name}' must be numeric"}

    raw_steps = arguments.get("steps")
    raw_expr = str(arguments.get("expression") or "").strip()

    step_items: List[Tuple[str, str]] = []
    if isinstance(raw_steps, list) and raw_steps:
        for idx, item in enumerate(raw_steps, start=1):
            if isinstance(item, dict):
                step_expr = str(item.get("expr") or item.get("expression") or "").strip()
                step_name = str(item.get("name") or item.get("var") or "").strip()
                if not step_name and step_expr:
                    m = _ASSIGN_RE.match(step_expr)
                    if m:
                        step_name, step_expr = m.group(1), m.group(2).strip()
                step_items.append((step_name or f"step_{idx}", step_expr))
            elif isinstance(item, str):
                text = item.strip()
                m = _ASSIGN_RE.match(text)
                if m:
                    step_items.append((m.group(1), m.group(2).strip()))
                else:
                    step_items.append((f"step_{idx}", text))
            else:
                return {"status": "error", "message": f"Invalid step entry at index {idx}: {item!r}"}
    elif raw_expr:
        m = _ASSIGN_RE.match(raw_expr)
        if m:
            step_items.append((m.group(1), m.group(2).strip()))
        else:
            step_items.append(("result", raw_expr))
    else:
        return {
            "status": "error",
            "message": "Provide either 'steps' (ordered list of calculation steps) or 'expression'.",
        }

    evaluated_steps: List[Dict[str, Any]] = []
    last_value: Optional[Number] = None

    def _expand_expression(expr_text: str, current_env: Dict[str, Number]) -> str:
        def _replace_ident(match: re.Match[str]) -> str:
            ident = match.group(1)
            if ident in current_env and ident not in ALLOWED_FUNCTIONS:
                return str(current_env[ident])
            return ident

        return re.sub(r"\b([A-Za-z_][A-Za-z0-9_]*)\b", _replace_ident, expr_text)

    for idx, (step_name, step_expr) in enumerate(step_items, start=1):
        expanded_expr = _expand_expression(step_expr, env)
        try:
            val = _evaluate_expression(step_expr, env)
        except Exception as exc:
            return {
                "status": "error",
                "failed_step": idx,
                "step_name": step_name,
                "expr": step_expr,
                "expanded_expr": expanded_expr,
                "completed_steps": evaluated_steps,
                "message": f"Error in step {idx} ('{step_name}' = '{step_expr}'): {exc}",
            }
        env[step_name] = val
        last_value = val
        evaluated_steps.append({
            "step": idx,
            "name": step_name,
            "expr": step_expr,
            "expanded_expr": expanded_expr,
            "value": val,
        })

    return {
        "status": "success",
        "steps": evaluated_steps,
        "variables": env,
        "result": last_value,
    }
