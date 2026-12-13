"""Token vocabulary shared by the AlphaGPT service and its isolated model process."""

MAX_TOKENS = 7
WINDOWS = (2, 3, 5, 10, 20)
NUMERIC_CONSTANTS = (1, 2, 0.01, 0.1, 100, 10000)
BINARY_SYMBOLS = {"add": "+", "sub": "-", "mul": "*", "div": "/"}
OPERATORS = (
    ("neg", 1, None),
    ("add", 2, None),
    ("sub", 2, None),
    ("mul", 2, None),
    ("div", 2, None),
    *((op, 1, window) for op in ("lag", "rolling_mean", "rolling_std") for window in WINDOWS),
)


class FormulaGrammar:
    """Generate prefix trees from the operators and terminals admitted by the vocabulary."""

    def __init__(self, fields, seeds=(), *, max_tokens=None, constants=()):
        self.max_tokens = MAX_TOKENS if max_tokens is None else max_tokens
        if not fields or any(not isinstance(field, str) for field in fields) or len(set(fields)) != len(fields):
            raise ValueError("Formula vocabulary requires distinct fields")
        self.vocabulary = (("start", 0, None), *OPERATORS, *(("field", 0, field) for field in fields))
        self.vocabulary += tuple(("number", 0, value) for value in constants)
        self.seed_offset = len(self.vocabulary)
        self.vocabulary += tuple(("seed", 0, seed) for seed in seeds)
        self.seed_count = len(seeds)

    def used_seeds(self, tokens):
        return {token - self.seed_offset for token in tokens if token >= self.seed_offset}

    def allowed(self, length, open_slots):
        """Mask choices that leave more operands than the remaining token budget."""
        remaining = self.max_tokens - length - 1
        return [
            index
            for index, (_, arity, _) in enumerate(self.vocabulary[1:], 1)
            if (length or arity) and open_slots - 1 + arity <= remaining
        ]

    def decode(self, tokens):
        if not isinstance(tokens, list) or not 2 <= len(tokens) <= self.max_tokens:
            raise ValueError("Invalid formula token sequence length")
        open_slots = 1
        for index, token in enumerate(tokens):
            if not open_slots or type(token) is not int or token not in self.allowed(index, open_slots):
                raise ValueError("Invalid formula token")
            open_slots += self.vocabulary[token][1] - 1
        if open_slots:
            raise ValueError("Incomplete formula")

        stream = iter(tokens)
        expand = bool(self.used_seeds(tokens))

        def expression():
            operator, arity, value = self.vocabulary[next(stream)]
            operands = [expression() for _ in range(arity)]
            if operator == "seed":
                return value
            if expand:
                return [operator, *operands, *([value] if value is not None else [])]
            if operator == "field":
                return value
            if operator == "number":
                return str(value)
            if operator == "neg":
                return f"-({operands[0]})"
            if arity == 2:
                return f"({operands[0]} {BINARY_SYMBOLS[operator]} {operands[1]})"
            return f"{operator}({operands[0]}, {value})"

        return expression()
