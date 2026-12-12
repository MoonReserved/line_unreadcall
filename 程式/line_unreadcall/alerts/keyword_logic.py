# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Boolean keyword expression parser and matcher (AND, OR, NOT, and half-width parentheses)."""
from functools import lru_cache

OPERATORS = {'AND', 'OR', 'NOT'}


def tokenize(expression):
    s = expression.strip()
    tokens = []
    term_start = term_end = None

    def flush_term():
        nonlocal term_start, term_end
        if term_start is not None:
            tokens.append(('TERM', s[term_start:term_end], False))
            term_start = term_end = None

    i, length = 0, len(s)
    while i < length:
        ch = s[i]
        if ch.isspace():
            i += 1
        elif ch == '(':
            flush_term()
            tokens.append(('LPAREN', '(', False))
            i += 1
        elif ch == ')':
            flush_term()
            tokens.append(('RPAREN', ')', False))
            i += 1
        elif ch == '"' and term_start is None:
            end = s.find('"', i + 1)
            if end == -1:
                raise ValueError('引號未成對關閉；關鍵字直接輸入即可，不需加引號')
            if end + 1 < length and not s[end + 1].isspace() and s[end + 1] not in '()':
                raise ValueError('引號後方請留空白或接半形括號；一般關鍵字不需加引號')
            inner = s[i + 1:end]
            if not inner.strip():
                raise ValueError('引號內的關鍵字不可為空白；一般關鍵字不需加引號')
            tokens.append(('TERM', inner, True))
            i = end + 1
        else:
            j = i
            while j < length and not s[j].isspace() and s[j] not in '()':
                j += 1
            word = s[i:j]
            upper = word.upper()
            if upper in OPERATORS:
                flush_term()
                tokens.append((upper, upper, False))
            else:
                if term_start is None:
                    term_start = i
                term_end = j
            i = j
    flush_term()
    return tokens


@lru_cache(maxsize=512)
def parse_expression(expression):
    tokens = tokenize(expression)
    if not tokens:
        raise ValueError('關鍵字不可為空白')
    if len(tokens) > 1:
        for kind, value, quoted in tokens:
            if kind == 'TERM' and not quoted and value.count('（') != value.count('）'):
                raise ValueError('優先順序請使用半形括號 ( )，勿使用全形括號（ ）')

    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else None

    def parse_or():
        nonlocal pos
        node = parse_and()
        while (tok := peek()) is not None and tok[0] == 'OR':
            pos += 1
            node = ('OR', node, parse_and())
        return node

    def parse_and():
        nonlocal pos
        node = parse_not()
        while (tok := peek()) is not None and tok[0] == 'AND':
            pos += 1
            node = ('AND', node, parse_not())
        return node

    def parse_not():
        nonlocal pos
        if (tok := peek()) is not None and tok[0] == 'NOT':
            pos += 1
            return ('NOT', parse_not())
        return parse_primary()

    def parse_primary():
        nonlocal pos
        tok = peek()
        if tok is None:
            prev = tokens[pos - 1][0]
            if prev == 'LPAREN':
                raise ValueError('半形括號未成對關閉，請補上 )')
            if prev == 'NOT':
                raise ValueError('NOT 後方請填寫要排除的關鍵字或括號條件')
            raise ValueError(f'{prev} 後方請填寫關鍵字或括號條件')
        kind, value, _ = tok
        if kind == 'LPAREN':
            pos += 1
            if (inner := peek()) is not None and inner[0] == 'RPAREN':
                raise ValueError('半形括號 ( ) 內請填寫關鍵字條件')
            node = parse_or()
            closing = peek()
            if closing is None:
                raise ValueError('半形括號未成對關閉，請補上 )')
            if closing[0] != 'RPAREN':
                raise ValueError(_unexpected_token_message(closing[0]))
            pos += 1
            return node
        if kind == 'TERM':
            pos += 1
            return ('TERM', value.casefold())
        if kind == 'RPAREN':
            if pos == 0:
                raise ValueError('半形括號未成對，開頭不可為 )')
            prev = tokens[pos - 1][0]
            raise ValueError(f'{prev} 後方請填寫關鍵字，不可直接接 )')
        if pos == 0 or tokens[pos - 1][0] == 'LPAREN':
            raise ValueError(f'條件開頭不可為 {kind}')
        prev = tokens[pos - 1][0]
        raise ValueError(f'{prev} 後方不可直接接 {kind}，請填寫關鍵字')

    ast = parse_or()
    if pos < len(tokens):
        next_kind = tokens[pos][0]
        if next_kind == 'RPAREN':
            raise ValueError('半形括號未成對，有多餘的 )')
        raise ValueError(_unexpected_token_message(next_kind))
    return ast


def _unexpected_token_message(kind):
    if kind == 'NOT':
        return 'NOT 前方請加上 AND（例如：緊急 AND NOT 測試）'
    if kind == 'LPAREN':
        return '括號前方請加上 AND 或 OR'
    return '兩個條件之間請加上 AND 或 OR'


def validate_expression(expression):
    snippet = expression.strip()
    try:
        parse_expression(snippet)
    except ValueError as error:
        raise ValueError(f'關鍵字條件「{snippet}」語法錯誤：{error}') from None


def evaluate(node, folded_body):
    op = node[0]
    if op == 'TERM':
        return node[1] in folded_body
    if op == 'NOT':
        return not evaluate(node[1], folded_body)
    if op == 'AND':
        return evaluate(node[1], folded_body) and evaluate(node[2], folded_body)
    if op == 'OR':
        return evaluate(node[1], folded_body) or evaluate(node[2], folded_body)
    raise ValueError(f'未知的布林運算節點：{op}')


def matches_expression(body, expression):
    return evaluate(parse_expression(expression.strip()), (body or '').casefold())


def matches_any(body, expressions):
    folded = (body or '').casefold()
    return any(evaluate(parse_expression(expr.strip()), folded) for expr in expressions)
