"""parser.py — recursive-descent parser. 1:1 port of hlsl Compiler/Lang/Parser.cs (itself a
1:1 port of shaders/src/lang/parser.js). reference/01 §2-§7. Produces a Program AST dict.

PARITY-CRITICAL behaviors replicated:
  - Numeric +-*/ are CONSTANT-FOLDED at parse time in double, left-to-right within a
    precedence level; operands MUST be Number literals (else "Expected number")
    (reference/01 §4.4). Math.PI = 3.141592653589793.
  - HEX color: int(pair,16)/255 in double; 3-digit char duplication; alpha default 1.0;
    8-digit alpha A/255 (reference/01 §5).
  - Special-form transforms in order: from, osc (4-way heuristic), midi, audio, read, read3d
    (reference/01 §4.2).
  - memberTokens / exprStart / namespaceTokens membership (reference/01 §2.1).
  - `search` mandatory + position-restricted; `render` terminates the program; duplicate
    render throws (reference/01 §3.1). Inline namespace `a.b()` forbidden (§4.2.2/§4.3).

AST nodes are plain dicts (ast.NodeKind type strings). Kwargs are plain dicts — Python dicts
preserve insertion order, matching the reference's order-significant JS kwarg objects.
"""

import copy
import math
import re

from . import ast
from .ast import NodeKind as K
from . import enums
from .randomize import RANDOM_FUNCTIONS
from .token import TokenType as T, Token
from .dsl_syntax_error import DslSyntaxError, coord_str
from . import diagnostics as _diag

class _Block(list):
    """Block body (list) with a trailingComments attribute, mirroring the
    reference's non-enumerable `trailingComments` property on block arrays."""
    pass


_EXPR_START = frozenset([
    T.PLUS, T.MINUS, T.NUMBER, T.HEX, T.FUNC, T.STRING, T.IDENT, T.OUTPUT_REF, T.SOURCE_REF,
    T.VOL_REF, T.GEO_REF, T.MESH_REF, T.XYZ_REF, T.VEL_REF, T.RGBA_REF, T.LPAREN, T.LBRACKET,
    T.TRUE, T.FALSE,
])

_MEMBER_TOKENS = frozenset([
    T.IDENT, T.SOURCE_REF, T.OUTPUT_REF, T.VOL_REF, T.GEO_REF, T.MESH_REF, T.XYZ_REF, T.VEL_REF,
    T.RGBA_REF, T.LET, T.RENDER, T.TRUE, T.FALSE, T.IF, T.ELIF, T.ELSE, T.BREAK, T.CONTINUE,
    T.RETURN, T.WRITE, T.WRITE3D, T.SUBCHAIN,
])

_NAMESPACE_TOKENS = frozenset([
    T.IDENT, T.RENDER, T.WRITE, T.WRITE3D, T.TRUE, T.FALSE, T.IF, T.ELIF, T.ELSE, T.BREAK,
    T.CONTINUE, T.RETURN,
])

_OSC_KWARG_KEYS = frozenset(['type', 'min', 'max', 'speed', 'offset', 'seed'])

# TouchDesigner 2.x caps expression nesting at 512 steps (the reference rejects
# the step after it with P001 "Maximum nesting of 512 exceeded").  Each unary
# sign and each call argument list costs one step, so a sign run shares its
# budget with the calls that lexically enclose it: `noise(X)` accepts 511 signs,
# `noise(outer(X))` 510, while `vec2(X, 0)` still accepts 511 because the first
# argument's call has already closed when the second parses.  Grouping is not a
# step (the 300-paren recursion behaviour is unchanged).
_MAX_UNARY_SIGNS = 512


class _MetaNode(dict):
    """AST dict carrying non-serialized metadata.

    Mirrors the reference's non-enumerable node fields (parser.js defines
    `planIndex` on top-level `let` nodes and `position` on Ident nodes with
    Object.defineProperty(..., {enumerable: false}), so JSON dumps of the
    reference AST exclude them). Attributes live outside the dict, so
    structural comparisons against the reference AST JSON see only the dict
    keys. `__deepcopy__` returns a plain dict, mirroring the reference
    validator's JSON-round-trip clone(), which drops non-enumerable fields.
    """

    def __deepcopy__(self, memo):
        return {key: copy.deepcopy(value, memo) for key, value in self.items()}


from .effect_registry import EffectRegistry


def parse(tokens, registry=None, options=None, **kwargs):
    """Entry point — parse a token list into a Program AST dict (reference/01 §3.1)."""
    if registry is None:
        registry = EffectRegistry()
    opts = dict(options or {})
    opts.update(kwargs)
    normalized = []
    for tok in tokens:
        if isinstance(tok, dict):
            normalized.append(Token(tok.get('type'), tok.get('lexeme', ''), tok.get('line'), tok.get('col', tok.get('column'))))
        else:
            normalized.append(tok)
    # `_parse_program` stops on EOF and dereferences `_tokens[current]`, so an
    # empty stream or one whose terminator was truncated must not reach it as a
    # bare IndexError. §1.1 makes a trailing EOF token part of the contract;
    # restore it rather than crash on a caller-built token list. The position is
    # the end of the last lexeme: a multi-line COMMENT/STRING lexeme moves the
    # line too, so counting only columns would name a spot the lexer never
    # reaches. Columns are UTF-16 code units, counted rather than encoded so a
    # lone surrogate stays one unit instead of raising (§1.2). Tokens without
    # usable line/col - absent, `bool`, or non-positive, all of which
    # `_parser_error` would otherwise reject while synthesising the EOF - fall
    # back to 1:1.
    if not normalized or getattr(normalized[-1], 'type', None) != T.EOF:
        line, col = 1, 1
        if normalized:
            last = normalized[-1]
            if _usable_coord(last.line) and _usable_coord(last.col):
                # Prefer the span the lexer actually scanned. `lexeme` is the
                # *content* of a STRING/FUNC token, so measuring it lands inside
                # the token (a restored EOF at 3:10 for `noise("a"` whose source
                # ends at 3:12), and a quote-heavy lexeme such as `"a\"b"` would
                # even run past end of source.
                end_line = getattr(last, 'end_line', None)
                end_col = getattr(last, 'end_col', None)
                if _usable_coord(end_line) and _usable_coord(end_col):
                    line, col = end_line, end_col
                else:
                    lexeme = last.lexeme or ''
                    breaks = lexeme.count('\n')
                    if breaks:
                        line = last.line + breaks
                        col = _u16_len(lexeme.rsplit('\n', 1)[-1]) + 1
                    else:
                        line = last.line
                        col = last.col + _u16_len(lexeme)
        normalized.append(Token(T.EOF, '', line, col))
    return _Parser(normalized, registry, opts)._parse_program()


def _usable_coord(value):
    """True for a 1-based coordinate `_parser_error` will keep (not `bool`)."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _u16_len(text):
    """Columns contributed by `text`: 2 per astral scalar, else 1 (§1.2).

    Counted, not encoded: a lone surrogate is one UTF-16 unit in JS but raises
    on a strict `utf-16-le` encode, which must not escape as a crash here.
    """
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text)


class _Parser:
    def __init__(self, tokens, registry, options=None):
        self._tokens = tokens
        self._registry = registry
        self._options = options or {}
        self._strict_subchain_arguments = self._options.get('subchainArguments') == 'strict'
        self._current = 0
        self._part_let_depth = None
        self._program_search_order = None         # None until `search` parsed
        self._directives = {}
        self._program_shaders = None              # None unless `shaders` pragma present
        self._program_namespace = {'imports': [], 'default': None}
        # Nesting steps currently in force: the calls whose argument list is
        # open plus the unary signs still being folded.  See _count_nesting.
        self._nest_depth = 0

    # --- cursor helpers -------------------------------------------------

    def _peek(self):
        return self._tokens[self._current]

    def _token_at(self, idx):
        return self._tokens[idx] if 0 <= idx < len(self._tokens) else None

    def _advance(self):
        t = self._tokens[self._current]
        if self._part_let_depth is not None:
            if t.type in (T.LPAREN, T.LBRACKET, T.LBRACE):
                self._part_let_depth += 1
            elif t.type in (T.RPAREN, T.RBRACKET, T.RBRACE):
                self._part_let_depth -= 1
        self._current += 1
        return t

    def _parser_error(self, code, msg, token=None, line=None, col=None, severity_override=None):
        position = getattr(token, 'position', None) if token is not None else None
        if isinstance(token, dict) and position is None:
            position = token.get('position')
        has_position = (
            isinstance(position, dict)
            and isinstance(position.get('line'), int)
            and not isinstance(position.get('line'), bool)
            and position['line'] > 0
            and isinstance(position.get('column'), int)
            and not isinstance(position.get('column'), bool)
            and position['column'] > 0
            and isinstance(position.get('start'), int)
            and not isinstance(position.get('start'), bool)
            and position['start'] >= 0
            and isinstance(position.get('end'), int)
            and not isinstance(position.get('end'), bool)
            and position['end'] >= position['start']
        )
        if token is not None:
            if isinstance(token, dict):
                line_val = token.get('line')
                col_val = token.get('col', token.get('column'))
            else:
                line_val = getattr(token, 'line', None)
                col_val = getattr(token, 'col', None)
        else:
            line_val = line
            col_val = col

        has_location = (
            isinstance(line_val, int)
            and not isinstance(line_val, bool)
            and line_val > 0
            and isinstance(col_val, int)
            and not isinstance(col_val, bool)
            and col_val > 0
        )
        diagnostic = {
            "code": code,
            "stage": _diag.stage(code) if code in _diag._TABLE else "parser",
            "severity": severity_override or (_diag.severity(code) if code in _diag._TABLE else "error"),
            "message": msg,
            "location": {"line": position['line'], "column": position['column']} if has_position else ({"line": line_val, "column": col_val} if has_location else None),
            "span": {"start": position['start'], "end": position['end']} if has_position else None,
        }
        return DslSyntaxError(
            msg,
            line=position['line'] if has_position else (line_val if has_location else None),
            col=position['column'] if has_position else (col_val if has_location else None),
            diagnostic=diagnostic,
        )

    def _parser_error_at(self, code, core, token, suffix=""):
        line_val = getattr(token, 'line', None) if token is not None else None
        col_val = getattr(token, 'col', None) if token is not None else None
        msg = "%s at line %s col %s%s" % (core, coord_str(line_val), coord_str(col_val), suffix)
        return self._parser_error(code, msg, token=token)

    def _expect(self, type_, msg):
        t = self._peek()
        if t.type == type_:
            return self._advance()

        line_val = getattr(t, 'line', None)
        col_val = getattr(t, 'col', None)
        msg_str = "%s at line %s col %s" % (msg, coord_str(line_val), coord_str(col_val))
        code = "P002" if type_ == T.RPAREN else "P001"
        raise self._parser_error(code, msg_str, token=t)

    def _collect_comments(self):
        comments = []
        while self._peek() is not None and self._peek().type == T.COMMENT:
            comments.append(self._advance().lexeme)
        return comments

    # --- program (reference/01 §3.1) ------------------------------------

    def _parse_program(self):
        plans = []
        parts = []
        vars_ = []
        render = None
        trailing_comments = []

        def has_body_statements():
            return bool(plans or vars_ or parts or render is not None)

        while self._peek().type != T.EOF:
            if self._peek().type == T.SEMICOLON:
                self._advance()
                continue
            leading_comments = self._collect_comments()
            if self._peek().type == T.EOF:
                if leading_comments:
                    trailing_comments.extend(leading_comments)
                break
            if self._peek().type == T.SEARCH:
                if has_body_statements():
                    t = self._peek()
                    raise self._parser_error_at("P004", "'search' directive must appear before other statements", t)
                self._parse_search_directive()
                continue
            if self._peek().lexeme in ('seed', 'gamut', 'migration'):
                name = self._peek().lexeme
                # `migration` is a directive only when the token after it (and
                # after any comments) is neither '(' nor '.'.
                if self._is_directive_start(name, skip_comments=(name == 'migration')):
                    self._parse_program_directive(has_body_statements())
                    continue
            if self._is_directive_start('shaders'):
                self._parse_shaders_directive(has_body_statements())
                continue
            t = self._peek()
            if (t.type == T.IDENT and t.lexeme == 'part'
                    and getattr(self._token_at(self._current + 1), 'type', None) == T.IDENT
                    and getattr(self._token_at(self._current + 2), 'type', None) == T.LBRACE):
                self._advance()
                name = self._advance().lexeme
                decl = _MetaNode(type=K.PartDecl, name=name, body=self._parse_part_body(),
                                 loc=ast.loc(t.line, t.col))
                decl.plan_index = len(plans)
                if leading_comments:
                    decl['leadingComments'] = leading_comments
                parts.append(decl)
                continue
            if self._peek().type == T.RENDER:
                if render is not None:
                    t = self._peek()
                    raise self._parser_error_at("P005", "Duplicate render() directive", t)
                render = self._parse_render_directive()
                while self._peek().type == T.SEMICOLON:
                    self._advance()
                if leading_comments and render is not None:
                    render['leadingComments'] = leading_comments
                trailing = self._collect_comments()
                if trailing:
                    trailing_comments.extend(trailing)
                break  # render TERMINATES program parse (reference/01 §3.1d)
            stmt = self._parse_statement()
            if leading_comments and stmt is not None:
                stmt['leadingComments'] = leading_comments
            if stmt is not None and stmt.get('type') == K.VarAssign:
                # Statement order: the number of plans written before this
                # let. The reference keeps this as a non-enumerable field, so
                # it rides outside the dict (reference/02 §3 declaration
                # order reads it).
                meta_stmt = _MetaNode(stmt)
                meta_stmt.plan_index = len(plans)
                vars_.append(meta_stmt)
            elif stmt is not None:
                plans.append(stmt)
            while self._peek().type == T.SEMICOLON:
                self._advance()

        if self._is_directive_start('shaders'):
            self._parse_shaders_directive(has_body_statements())
        self._expect(T.EOF, "Expected end of input")
        if not self._program_search_order:
            last = self._tokens[-1] if self._tokens else None
            msg = ("Missing required 'search' directive. Every program must start "
                   "with 'search <namespace>, ...' to specify namespace search order.")
            raise self._parser_error("P004", msg, token=last)

        # namespace meta (deep copy, reference/01 §6.1).
        meta = {
            'imports': [{'name': imp['name'], 'source': imp['source'], 'explicit': imp['explicit']}
                        for imp in self._program_namespace['imports']],
            'default': None,
            'searchOrder': list(self._program_search_order),
        }
        d = self._program_namespace['default']
        if d is not None:
            meta['default'] = {'name': d['name'], 'source': d['source'], 'explicit': d['explicit']}

        program = {'type': K.Program, 'plans': plans, 'render': render, 'namespace': meta}
        if self._program_shaders is not None:
            program['shaders'] = self._program_shaders
        program.update(self._directives)
        if parts:
            program['parts'] = parts
        if vars_:
            program['vars'] = vars_
        if trailing_comments:
            program['trailingComments'] = trailing_comments
        return program

    def _parse_program_directive(self, has_body_statements):
        token = self._advance()
        name = token.lexeme
        code = {'seed': 'P011', 'gamut': 'P012', 'migration': 'P013'}[name]
        if name in self._directives:
            raise self._parser_error_at(code, f"Only one {name} directive is allowed per program", token)
        if has_body_statements:
            raise self._parser_error_at(code, f"'{name}' directive must appear before other statements", token)
        if not self._program_search_order:
            raise self._parser_error_at(code, f"'{name}' directive must follow the search directive", token)
        if name == 'migration':
            # Comments may separate `migration` from its revision.
            self._collect_comments()
        value = self._peek()
        if name == 'gamut':
            if value.type != T.IDENT or value.lexeme != 'p3':
                raise self._parser_error_at(code, "The gamut must be p3", value)
            parsed = value.lexeme
        else:
            lower = 0 if name == 'seed' else 1
            if (value.type != T.NUMBER or not re.fullmatch(r'[0-9]+', value.lexeme)
                    or not lower <= float(value.lexeme) <= 4294967295):
                label = 'seed' if name == 'seed' else 'migration revision'
                raise self._parser_error_at(code, f"The {label} must be a whole number from {lower} to 4294967295", value)
            parsed = int(float(value.lexeme))
        self._advance()
        self._directives[name] = {'value': parsed, 'loc': ast.loc(token.line, token.col)}
        while self._peek().type == T.SEMICOLON:
            self._advance()

    def _is_directive_start(self, name, skip_comments=False):
        t = self._peek()
        if t is None or t.type != T.IDENT or t.lexeme != name:
            return False
        idx = self._current + 1
        if skip_comments:
            while getattr(self._token_at(idx), 'type', None) == T.COMMENT:
                idx += 1
        nxt = self._token_at(idx)
        nxt_type = nxt.type if nxt is not None else None
        return nxt_type not in (T.LPAREN, T.DOT)

    @staticmethod
    def _is_valid_shaders_version(version):
        parts = version.split('.')
        if not (1 <= len(parts) <= 3):
            return False
        if parts[0] != '1':
            return False
        for p in parts[1:]:
            if not (p == '0' or (len(p) > 0 and p[0] != '0' and p.isdigit())):
                return False
        return True

    def _parse_shaders_directive(self, has_body_statements):
        t = self._advance()  # consume 'shaders'
        if self._program_shaders is not None:
            raise self._parser_error_at("P014", "Only one shaders directive is allowed per program", t)
        if has_body_statements:
            raise self._parser_error_at("P014", "'shaders' directive must appear before other statements", t)
        if self._program_search_order is None:
            raise self._parser_error_at("P014", "'shaders' directive must follow the search directive", t)
        first = self._peek()
        if first.type != T.NUMBER or first.line != t.line:
            raise self._parser_error_at("P014", "The shaders version must be a 1.x version (1, 1.0, or 1.0.353)", first)
        prev = self._advance()
        version = prev.lexeme
        while (self._peek().type == T.NUMBER
               and self._peek().lexeme.startswith('.')
               and self._peek().line == prev.line
               and self._peek().col == prev.col + len(prev.lexeme)):
            prev = self._advance()
            version += prev.lexeme
        trailing = self._peek()
        if trailing.line == t.line and trailing.type not in (T.EOF, T.SEMICOLON, T.COMMENT):
            raise self._parser_error_at("P014", "Unexpected token '%s' in shaders directive" % trailing.lexeme, trailing)
        if not self._is_valid_shaders_version(version):
            raise self._parser_error_at("P014", "The shaders version '%s' must be a 1.x version (1, 1.0, or 1.0.353)" % version, first)
        self._program_shaders = {'value': version, 'loc': ast.loc(t.line, t.col)}
        while self._peek().type == T.SEMICOLON:
            self._advance()

    def _parse_search_directive(self):
        if self._program_search_order is not None:
            t = self._peek()
            raise self._parser_error_at("P004", "Only one search directive is allowed per program", t)
        self._advance()  # consume 'search'
        namespaces = []

        first = self._peek()
        if first.type not in _NAMESPACE_TOKENS:
            raise self._parser_error_at("P004", "Expected namespace identifier after search", first)
        self._advance()
        self._validate_namespace(first)
        namespaces.append(first.lexeme)

        while self._peek().type == T.COMMA:
            self._advance()
            ns_tok = self._peek()
            if ns_tok.type not in _NAMESPACE_TOKENS:
                raise self._parser_error_at("P004", "Expected namespace identifier after comma", ns_tok)
            self._advance()
            self._validate_namespace(ns_tok)
            namespaces.append(ns_tok.lexeme)

        self._program_search_order = namespaces
        self._program_namespace['imports'] = [
            {'name': nm, 'source': 'search', 'explicit': True} for nm in namespaces]
        self._program_namespace['default'] = {'name': namespaces[0], 'source': 'search', 'explicit': True}

        while self._peek().type == T.SEMICOLON:
            self._advance()

    def _validate_namespace(self, token):
        ns = token.lexeme
        if self._registry is None or not self._registry.is_valid_namespace(ns):
            valid = ''
            if self._registry is not None:
                valid = ', '.join(self._registry.namespaces)
            msg = "Invalid namespace '%s' at line %s col %s. Valid namespaces: %s" % (
                ns, coord_str(token.line), coord_str(token.col), valid
            )
            raise self._parser_error("P004", msg, token=token)

    def _parse_render_directive(self):
        self._advance()  # consume 'render'
        self._expect(T.LPAREN, "Expect '('")
        if self._peek().type != T.OUTPUT_REF:
            raise self._parser_error("P005", "Expected output reference in render()", token=self._peek())
        out_ref = {'type': K.OutputRef, 'name': self._advance().lexeme}
        self._expect(T.RPAREN, "Expect ')'")
        return out_ref

    # --- statements (reference/01 §3.3) ---------------------------------

    def _parse_block(self, skip_comments=False):
        # A branch brace may follow a comment: `if (1) /*a*/ { break }`. The
        # comment is retained on the block and attaches to its first statement
        # (or to trailingComments when the block is empty), exactly as it would
        # if it sat just inside the brace.
        pending = self._collect_comments() if skip_comments else []
        self._expect(T.LBRACE, "Expect '{'")
        body = _Block()
        while True:
            # Comments attach to the next statement, as at top level
            leading_comments = pending + self._collect_comments()
            pending = []
            if self._peek().type == T.RBRACE:
                # Comments before '}' have no statement. Keep them on the block.
                if leading_comments:
                    body.trailingComments = leading_comments
                break
            stmt = self._parse_statement()
            if leading_comments and stmt is not None:
                stmt['leadingComments'] = leading_comments
            if stmt is not None:
                body.append(stmt)
            while self._peek().type == T.SEMICOLON:
                self._advance()
        self._expect(T.RBRACE, "Expect '}'")
        return body

    def _parse_condition(self):
        # `if`/`elif` conditions tolerate comments before '(', after '(' and
        # before ')' (canonical parser.js skips them at each of those points).
        saved = self._current
        self._collect_comments()
        if self._peek().type != T.LPAREN:
            self._current = saved
        self._expect(T.LPAREN, "Expect '('")
        self._collect_comments()
        condition = self._parse_additive()
        self._collect_comments()
        self._expect(T.RPAREN, "Expect ')'")
        return condition

    def _parse_part_body(self):
        self._expect(T.LBRACE, "Expect '{'")
        body = []
        while True:
            comments = self._collect_comments()
            if self._peek().type == T.RBRACE:
                break
            if (self._peek().type == T.DOT or
                    (self._is_maybe_start(self._current) and self._maybe_body_is_tail(self._current))):
                stmt = {'type': K.ChainTail, 'chain': self._parse_chain_tail()}
            else:
                stmt = self._parse_statement(in_part=True)
            if comments:
                stmt['leadingComments'] = comments
            body.append(stmt)
            while self._peek().type == T.SEMICOLON:
                self._advance()
        self._expect(T.RBRACE, "Expect '}'")
        return body

    def _part_let_tail_dot(self, index):
        # A new line can start a tail after a part let, never inside a value.
        if self._part_let_depth != 0:
            return False
        previous = index - 1
        while previous >= 0 and self._tokens[previous].type == T.COMMENT:
            previous -= 1
        return previous >= 0 and self._tokens[index].line > self._tokens[previous].line

    def _parse_statement(self, in_part=False):
        if self._peek().type == T.SEARCH:
            t = self._peek()
            raise self._parser_error_at("P004", "'search' directive is only allowed at the start of the program", t)
        for name, code in (('seed', 'P011'), ('gamut', 'P012'), ('migration', 'P013')):
            if self._is_directive_start(name, skip_comments=(name == 'migration')):
                raise self._parser_error_at(code, f"'{name}' directive must appear before other statements", self._peek())
        if self._is_directive_start('shaders'):
            t = self._peek()
            raise self._parser_error_at("P014", "'shaders' directive must appear before other statements", t)
        if self._peek().type == T.LET:
            self._advance()
            name = self._expect(T.IDENT, "Expected identifier").lexeme
            self._expect(T.EQUAL, "Expect '='")
            if self._peek().type not in _EXPR_START:
                t = self._peek()
                raise self._parser_error_at("P001", "Expected expression after '='", t)
            previous = self._part_let_depth
            self._part_let_depth = 0 if in_part else None
            try:
                expr = self._parse_additive()
            finally:
                self._part_let_depth = previous
            return {'type': K.VarAssign, 'name': name, 'expr': expr}

        if self._is_maybe_start(self._current) and not self._maybe_body_is_tail(self._current):
            t = self._advance()  # consume 'maybe'
            self._expect(T.LPAREN, "Expect '('")
            probability = self._parse_additive()
            self._expect(T.RPAREN, "Expect ')'")
            body = self._parse_block()
            return {'type': K.MaybeStmt, 'probability': probability, 'body': body,
                    'loc': ast.loc(t.line, t.col)}

        tt = self._peek().type
        if tt == T.IF:
            self._advance()
            condition = self._parse_condition()
            then = self._parse_block(skip_comments=True)
            elif_ = []
            while True:
                saved = self._current
                self._collect_comments()
                if self._peek().type != T.ELIF:
                    self._current = saved
                    break
                self._advance()
                ec = self._parse_condition()
                body = self._parse_block(skip_comments=True)
                elif_.append({'condition': ec, 'then': body})
            else_branch = None
            saved = self._current
            self._collect_comments()
            if self._peek().type == T.ELSE:
                self._advance()
                else_branch = self._parse_block(skip_comments=True)
            else:
                self._current = saved
            return {'type': K.IfStmt, 'condition': condition, 'then': then,
                    'elif': elif_, 'else': else_branch}
        if tt == T.BREAK:
            self._advance()
            return {'type': K.Break}
        if tt == T.CONTINUE:
            self._advance()
            return {'type': K.Continue}
        if tt == T.RETURN:
            self._advance()
            if self._peek().type in _EXPR_START:
                return {'type': K.Return, 'value': self._parse_additive()}
            return {'type': K.Return}

        chain = self._parse_chain("statement")
        write = None
        write3d = None
        if chain:
            last = chain[-1]
            if last.get('type') == K.Write:
                write = last['surface']
            elif last.get('type') == K.Write3D:
                write3d = {'tex3d': last['tex3d'], 'geo': last['geo']}
        return {'chain': chain, 'write': write, 'write3d': write3d}

    # --- chains (reference/01 §4.1) -------------------------------------

    def _is_maybe_start(self, index):
        t = self._token_at(index)
        nxt = self._token_at(index + 1)
        return (t is not None and t.type == T.IDENT and t.lexeme == 'maybe'
                and nxt is not None and nxt.type == T.LPAREN)

    def _maybe_body_is_tail(self, index):
        i = index + 1
        depth = 0
        while i < len(self._tokens):
            tt = self._tokens[i].type
            if tt == T.LPAREN:
                depth += 1
            elif tt == T.RPAREN:
                depth -= 1
                if depth == 0:
                    break
            i += 1
        i += 1
        tok = self._token_at(i)
        if tok is None or tok.type != T.LBRACE:
            return False
        i += 1
        while i < len(self._tokens) and self._tokens[i].type == T.COMMENT:
            i += 1
        tok = self._token_at(i)
        return tok is not None and tok.type == T.DOT

    def _parse_maybe_tail(self):
        t = self._advance()  # consume 'maybe'
        self._expect(T.LPAREN, "Expect '('")
        probability = self._parse_additive()
        self._expect(T.RPAREN, "Expect ')'")
        self._expect(T.LBRACE, "Expect '{'")
        body = self._parse_chain_tail()
        # Comments before '}' have no statement to attach to, exactly as in
        # _parse_block: `{ .write(o0) /*c*/ }` must not fail on the closer.
        self._collect_comments()
        self._expect(T.RBRACE, "Expect '}'")
        return {'type': K.MaybeTail, 'probability': probability, 'body': body,
                'loc': ast.loc(t.line, t.col)}

    def _parse_chain_tail(self):
        calls = []
        while True:
            saved_pos = self._current
            leading_comments = self._collect_comments()
            if self._is_maybe_start(self._current) and self._maybe_body_is_tail(self._current):
                tail = self._parse_maybe_tail()
                if leading_comments:
                    tail['leadingComments'] = leading_comments
                calls.append(tail)
                continue
            if self._peek().type != T.DOT:
                self._current = saved_pos
                break
            self._advance()
            all_comments = list(leading_comments)
            all_comments.extend(self._collect_comments())
            element = self._parse_chain_element("statement")
            if all_comments:
                element['leadingComments'] = all_comments
            calls.append(element)
        return calls

    def _parse_chain_element(self, context):
        next_type = self._peek().type
        if next_type == T.WRITE or next_type == T.WRITE3D:
            if context == "expression":
                t = self._peek()
                raise self._parser_error_at("P005", "'.write()' is only allowed in statement context", t)
            return self._parse_write_call()
        if next_type == T.SUBCHAIN:
            return self._parse_subchain_call()
        if self._is_maybe_start(self._current):
            return self._parse_maybe_tail()
        return self._parse_chain_call()

    def _parse_chain_call(self):
        token = self._peek()
        call = self._parse_call()
        if call.get('type') != K.Call or call['name'] != 'use':
            return call
        if len(call['args']) != 1:
            raise self._parser_error_at('P007', 'use() takes one part, and its other arguments by name,', token)
        use = {'type': K.Use, 'target': call['args'][0], 'loc': call['loc']}
        if 'kwargs' in call:
            use['kwargs'] = call['kwargs']
        return use

    def _parse_chain(self, context):
        first_call = self._parse_chain_call()
        calls = [first_call]
        while True:
            saved_pos = self._current
            leading_comments = self._collect_comments()
            if (context == "statement"
                    and self._is_maybe_start(self._current)
                    and self._maybe_body_is_tail(self._current)):
                tail = self._parse_maybe_tail()
                if leading_comments:
                    tail['leadingComments'] = leading_comments
                calls.append(tail)
                continue
            if (self._peek().type != T.DOT
                    or (context == 'expression' and self._part_let_tail_dot(self._current))):
                self._current = saved_pos  # comments belong to next statement
                break
            self._advance()  # consume '.'
            post_dot = self._collect_comments()
            all_comments = list(leading_comments)
            all_comments.extend(post_dot)

            element = self._parse_chain_element(context)
            if all_comments:
                element['leadingComments'] = all_comments
            calls.append(element)
        return calls

    def _parse_optional_write_id(self):
        t1 = self._token_at(self._current + 1)
        t2 = self._token_at(self._current + 2)
        if (self._peek().type == T.COMMA
                and t1 is not None and t1.type == T.IDENT and t1.lexeme == '_id'
                and t2 is not None and t2.type == T.COLON):
            self._advance()
            kw = {}
            self._parse_kwarg(kw)
            return kw.get('_id')
        return None

    def _parse_write_call(self):
        tok = self._peek()
        token_type = tok.type
        token_line = tok.line
        token_col = tok.col

        if token_type == T.WRITE:
            self._advance()
            self._expect(T.LPAREN, "Expect '('")
            pt = self._peek().type
            if pt == T.OUTPUT_REF:
                surface = {'type': K.OutputRef, 'name': self._advance().lexeme}
            elif pt == T.XYZ_REF:
                surface = {'type': K.XyzRef, 'name': self._advance().lexeme}
            elif pt == T.VEL_REF:
                surface = {'type': K.VelRef, 'name': self._advance().lexeme}
            elif pt == T.RGBA_REF:
                surface = {'type': K.RgbaRef, 'name': self._advance().lexeme}
            elif pt == T.MESH_REF:
                surface = {'type': K.MeshRef, 'name': self._advance().lexeme}
            elif pt == T.IDENT and self._peek().lexeme == "none":
                surface = {'type': K.OutputRef, 'name': self._advance().lexeme}
            else:
                p = self._peek()
                raise self._parser_error_at(
                    "P005",
                    "write() requires an explicit surface reference (e.g., o0, o1, xyz0, vel0, rgba0, mesh0, none)",
                    p,
                )
            elem_id = self._parse_optional_write_id()
            self._expect(T.RPAREN, "Expect ')'")
            node = {'type': K.Write, 'surface': surface, 'loc': ast.loc(token_line, token_col)}
            if elem_id is not None:
                node['_id'] = elem_id
            return node

        # WRITE3D
        self._advance()
        self._expect(T.LPAREN, "Expect '('")
        pt = self._peek().type
        if pt == T.OUTPUT_REF:
            tex3d = {'type': K.OutputRef, 'name': self._advance().lexeme}
        elif pt == T.VOL_REF:
            tex3d = {'type': K.VolRef, 'name': self._advance().lexeme}
        elif pt == T.IDENT:
            tex3d = {'type': K.Ident, 'name': self._advance().lexeme}
        else:
            p = self._peek()
            raise self._parser_error_at("P005", "Expected tex3d reference in write3d()", p)
        self._expect(T.COMMA, "Expect ',' between tex3d and geo in write3d()")
        pt = self._peek().type
        if pt == T.OUTPUT_REF:
            geo = {'type': K.OutputRef, 'name': self._advance().lexeme}
        elif pt == T.GEO_REF:
            geo = {'type': K.GeoRef, 'name': self._advance().lexeme}
        elif pt == T.IDENT:
            geo = {'type': K.Ident, 'name': self._advance().lexeme}
        else:
            p = self._peek()
            raise self._parser_error_at("P005", "Expected geo reference in write3d()", p)
        elem_id = self._parse_optional_write_id()
        self._expect(T.RPAREN, "Expect ')'")
        node = {'type': K.Write3D, 'tex3d': tex3d, 'geo': geo, 'loc': ast.loc(token_line, token_col)}
        if elem_id is not None:
            node['_id'] = elem_id
        return node

    def _parse_subchain_call(self):
        tok = self._peek()
        token_line = tok.line
        token_col = tok.col
        self._advance()  # consume 'subchain'
        self._expect(T.LPAREN, "Expect '(' after subchain")

        arg_diagnostics = []

        def report_arg_issue(code, message, token):
            if self._strict_subchain_arguments:
                raise self._parser_error(code, message, token=token, severity_override=_diag.SEVERITY_ERROR)
            pos = getattr(token, 'position', None) if token is not None else None
            if isinstance(token, dict) and pos is None:
                pos = token.get('position')
            has_pos = (
                isinstance(pos, dict)
                and isinstance(pos.get('line'), int)
                and not isinstance(pos.get('line'), bool)
                and pos['line'] > 0
                and isinstance(pos.get('column'), int)
                and not isinstance(pos.get('column'), bool)
                and pos['column'] > 0
                and isinstance(pos.get('start'), int)
                and not isinstance(pos.get('start'), bool)
                and pos['start'] >= 0
                and isinstance(pos.get('end'), int)
                and not isinstance(pos.get('end'), bool)
                and pos['end'] >= pos['start']
            )
            line_val = None
            col_val = None
            if token is not None:
                if isinstance(token, dict):
                    line_val = token.get('line')
                    col_val = token.get('col', token.get('column'))
                else:
                    line_val = getattr(token, 'line', None)
                    col_val = getattr(token, 'col', None)
            has_loc = (
                isinstance(line_val, int)
                and not isinstance(line_val, bool)
                and line_val > 0
                and isinstance(col_val, int)
                and not isinstance(col_val, bool)
                and col_val > 0
            )
            report = {
                'code': code,
                'message': message,
                'severity': _diag.severity(code),
            }
            if has_pos:
                report['location'] = {'line': pos['line'], 'column': pos['column']}
                report['span'] = {'start': pos['start'], 'end': pos['end']}
            elif has_loc:
                report['location'] = {'line': line_val, 'column': col_val}
            arg_diagnostics.append(report)

        name_val = None
        id_val = None
        iterations_val = None
        kwargs = {}
        # `parseSubchainCall` collects comments around ':' and ',', so a COMMENT
        # inside the argument list is a separator, not a token the loops see.
        # Comments skipped after the final argument are kept so that a missing
        # ')' is reported at the first of them, not at the token past them.
        tail_comment = None
        self._skip_comments()
        if self._peek().type != T.RPAREN:
            if self._peek().type == T.STRING:
                name_val = self._advance().lexeme  # positional name
                kwargs['name'] = name_val
                self._skip_comments()
                # No trailing comma after a positional name: `subchain("n",)`
                # must fall through to the ')' expectation below (P002).
            elif self._kwarg_head_at(self._current) is not None:
                while self._kwarg_head_at(self._current) is not None:
                    colon_at = self._kwarg_head_at(self._current)
                    key_token = self._advance()
                    key = key_token.lexeme
                    while self._current < colon_at:
                        self._advance()  # comments between key and ':'
                    self._advance()  # consume ':'
                    self._skip_comments()
                    # DSL LOOPS (hlsl additive): `iterations:` takes a NUMBER; name/id stay STRING.
                    if key == "iterations":
                        if self._peek().type != T.NUMBER:
                            p = self._peek()
                            raise self._parser_error_at("P006", "Expected number value for subchain iterations", p)
                        number_token = self._peek()
                        nval = float(self._advance().lexeme)
                        # A lexically valid but unrepresentable literal (`1e999`)
                        # parses to infinity; `int(math.floor(inf))` raises
                        # OverflowError, so refuse it as a controlled P006
                        # instead of crashing out of the parser.
                        if not math.isfinite(nval):
                            raise self._parser_error_at(
                                "P006", "Expected number value for subchain iterations", number_token)
                        iterations_val = int(math.floor(nval))
                        if iterations_val < 1:
                            iterations_val = 1
                    else:
                        if self._peek().type != T.STRING:
                            p = self._peek()
                            raise self._parser_error_at("P006", "Expected string value for subchain " + key, p)
                        val = self._advance().lexeme
                        key_line = getattr(key_token, 'line', None) if not isinstance(key_token, dict) else key_token.get('line')
                        key_col = getattr(key_token, 'col', None) if not isinstance(key_token, dict) else key_token.get('col', key_token.get('column'))
                        if key not in ("name", "id"):
                            report_arg_issue("P008", f"Unknown subchain argument '{key}' at line {coord_str(key_line)} col {coord_str(key_col)}. Valid keys: name, id. The value is discarded.", key_token)
                        elif key in kwargs:
                            report_arg_issue("P009", f"Duplicate subchain argument '{key}' at line {coord_str(key_line)} col {coord_str(key_col)}. The last value wins.", key_token)
                        kwargs[key] = val
                        if key == "name":
                            name_val = val
                        elif key == "id":
                            id_val = val
                    tail_comment = self._peek() if self._peek().type == T.COMMENT else None
                    self._skip_comments()
                    if self._peek().type == T.COMMA:
                        self._advance()
                        # A comment after the comma is a separator, not a tail.
                        tail_comment = None
                        self._skip_comments()
                    elif self._kwarg_head_at(self._current) is not None:
                        p = self._peek()
                        p_line = getattr(p, 'line', None) if not isinstance(p, dict) else p.get('line')
                        p_col = getattr(p, 'col', None) if not isinstance(p, dict) else p.get('col', p.get('column'))
                        report_arg_issue("P010", f"Missing ',' between subchain arguments at line {coord_str(p_line)} col {coord_str(p_col)}", p)
        # Only a comment run that ends the input locates the missing ')' at the
        # first comment (parser.js:1555 `afterComments(current)?.type !== 'EOF'`).
        # When a real token still follows, that token is the diagnostic site.
        if self._peek().type == T.EOF and tail_comment is not None:
            msg_str = "Expect ')' after subchain arguments at line %s col %s" % (
                coord_str(tail_comment.line), coord_str(tail_comment.col))
            raise self._parser_error("P002", msg_str, token=tail_comment)
        self._expect(T.RPAREN, "Expect ')' after subchain arguments")
        self._expect(T.LBRACE, "Expect '{' to start subchain body")

        body = []
        while self._peek().type != T.RBRACE:
            leading_comments = self._collect_comments()
            if self._peek().type == T.RBRACE:
                break
            if self._peek().type != T.DOT:
                p = self._peek()
                raise self._parser_error_at("P006", "Expected '.' before chain element in subchain body", p)
            self._advance()  # consume '.'
            post_dot = self._collect_comments()
            all_comments = list(leading_comments)
            all_comments.extend(post_dot)
            call = self._parse_call()
            if all_comments:
                call['leadingComments'] = all_comments
            body.append(call)
        self._expect(T.RBRACE, "Expect '}' to end subchain body")
        if not body:
            raise self._parser_error_at("P006", "Subchain body cannot be empty", tok)

        node = {'type': K.Subchain, 'name': name_val, 'id': id_val, 'body': body,
                'loc': ast.loc(token_line, token_col)}
        if iterations_val is not None:
            node['iterations'] = iterations_val
        if arg_diagnostics:
            node['subchainArgumentDiagnostics'] = arg_diagnostics
        return node

    def _kw_colon(self, idx):
        """True if token at idx is the ':' of an `IDENT :` kwarg head."""
        t = self._token_at(idx)
        return t is not None and t.type == T.COLON

    def _skip_comments(self):
        """Consume COMMENT tokens, mirroring a `collectComments()` call."""
        while self._peek() is not None and self._peek().type == T.COMMENT:
            self._advance()

    def _kwarg_head_at(self, idx):
        """Index of the ':' closing an `IDENT COMMENT* :` kwarg head, else None."""
        t = self._token_at(idx)
        if t is None or t.type != T.IDENT:
            return None
        probe = idx + 1
        while True:
            nxt = self._token_at(probe)
            if nxt is None:
                return None
            if nxt.type == T.COLON:
                return probe
            if nxt.type != T.COMMENT:
                return None
            probe += 1

    # --- calls (reference/01 §4.2) --------------------------------------

    def _parse_call(self):
        name_token = self._expect(T.IDENT, "Expected identifier")
        # Inline namespace `a.b()` forbidden (reference/01 §4.2.2).
        if self._peek().type == T.DOT:
            nxt = self._token_at(self._current + 1)
            if nxt is not None and nxt.type == T.IDENT:
                after = self._token_at(self._current + 2)
                if after is not None and after.type == T.LPAREN:
                    raise self._parser_error_at(
                        "P007",
                        "Inline namespace syntax '" + name_token.lexeme + "." + nxt.lexeme +
                        "()' is not allowed. Use 'search " + name_token.lexeme +
                        "' at the start of the program instead,",
                        name_token
                    )
        lparen = self._expect(T.LPAREN, "Expect '('")
        args = []
        kwargs = {}
        keyword = False
        positional = False
        # The open argument list is one nesting step of this call, located at
        # the '(' that opened it (canonical parser.js enters on the LPAREN).
        # The counter is released even when an argument raises, so a failed
        # parse cannot leak depth (each parse builds a fresh _Parser too).
        self._count_nesting(lparen)
        try:
            # parseCall collects comments before/after ':' and ',', and before ')'
            # (canonical parser.js), so an inline `/*...*/` never blocks the list.
            self._skip_comments()
            if self._peek().type != T.RPAREN:
                while True:
                    if self._kwarg_head_at(self._current) is not None:
                        keyword = True
                        self._parse_kwarg(kwargs)
                    else:
                        positional = True
                        args.append(self._parse_arg())
                    self._skip_comments()
                    if self._peek().type != T.COMMA:
                        break
                    self._advance()
                    self._skip_comments()
                    if self._peek().type == T.RPAREN:
                        break
            self._skip_comments()
            self._expect(T.RPAREN, "Expect ')'")
        finally:
            self._nest_depth -= 1

        call = {'type': K.Call, 'name': name_token.lexeme, 'args': args,
                'loc': ast.loc(name_token.line, name_token.col)}
        if keyword:
            call['kwargs'] = kwargs
        if keyword and positional:
            # Mixed form: the validator advances one positional cursor in
            # declaration order instead of indexing positionals by parameter
            # position (validator.js bindArguments).
            call['_mixedArgs'] = True

        # Special-form transforms (reference/01 §4.2, in this order).
        nm = name_token.lexeme
        if nm == "from":
            return self._transform_from(call, name_token)
        if nm == "osc":
            has_type_kwarg = kwargs is not None and 'type' in kwargs
            first_arg_is_osckind = (len(args) > 0 and args[0].get('type') == K.Member
                                    and args[0]['path'] and args[0]['path'][0] == "oscKind")
            is_bare_osc = len(args) == 0 and (kwargs is None or len(kwargs) == 0)
            has_only_osc_kwargs = kwargs is not None and len(kwargs) > 0 and self._all_osc_kwargs(kwargs)
            if has_type_kwarg or first_arg_is_osckind or is_bare_osc or has_only_osc_kwargs:
                return self._transform_osc(call, name_token)
            # else fall through: synth.osc generator effect
        if nm == "midi":
            return self._transform_midi(call, name_token)
        if nm == "audio":
            return self._transform_audio(call, name_token)
        if nm == "read":
            surface = args[0] if args else (
                (kwargs.get('tex') or kwargs.get('surface')) if kwargs is not None else None)
            node = {'type': K.Read, 'surface': surface, 'loc': ast.loc(name_token.line, name_token.col)}
            skip = kwargs.get('_skip') if kwargs is not None else None
            if skip is not None and skip.get('type') == K.Boolean and skip.get('value') is True:
                node['_skip'] = True
            if kwargs is not None and '_id' in kwargs:
                node['_id'] = kwargs['_id']
            return node
        if nm == "read3d":
            tex3d = args[0] if len(args) > 0 else (kwargs.get('tex3d') if kwargs is not None else None)
            geo = args[1] if len(args) > 1 else (kwargs.get('geo') if kwargs is not None else None)
            node = {'type': K.Read3D, 'tex3d': tex3d, 'geo': geo, 'loc': ast.loc(name_token.line, name_token.col)}
            skip = kwargs.get('_skip') if kwargs is not None else None
            if skip is not None and skip.get('type') == K.Boolean and skip.get('value') is True:
                node['_skip'] = True
            if kwargs is not None and '_id' in kwargs:
                node['_id'] = kwargs['_id']
            return node
        return call

    @staticmethod
    def _all_osc_kwargs(kwargs):
        for k in kwargs:
            if k not in _OSC_KWARG_KEYS:
                return False
        return True

    def _parse_arg(self):
        return self._parse_additive()

    def _parse_kwarg(self, obj):
        key = self._expect(T.IDENT, "Expected identifier").lexeme
        self._skip_comments()
        self._expect(T.COLON, "Expect ':'")
        self._skip_comments()
        if self._peek().type not in _EXPR_START:
            t = self._peek()
            raise self._parser_error_at("P001", "Expected expression after '='", t)
        at = self._peek()
        obj[key] = self._parse_arg()
        if key == '_id' and isinstance(obj[key], dict) and not obj[key].get('loc'):
            obj[key]['loc'] = ast.loc(at.line, at.col)

    # --- special-form transforms (reference/01 §4.6 / §7) ---------------

    def _transform_from(self, call, name_token):
        def fail(message):
            line_val = getattr(name_token, 'line', None) if name_token is not None else None
            col_val = getattr(name_token, 'col', None) if name_token is not None else None
            if (
                isinstance(line_val, int) and not isinstance(line_val, bool) and line_val > 0
                and isinstance(col_val, int) and not isinstance(col_val, bool) and col_val > 0
            ):
                raise self._parser_error_at('P007', message, name_token)
            raise self._parser_error('P007', message, token=name_token)
        if call.get('kwargs') is not None and len(call['kwargs']) > 0:
            fail("'from' does not support named arguments")
        if len(call['args']) != 2:
            fail("'from' requires exactly two arguments (namespace, call)")

        namespace_arg = call['args'][0]
        target_arg = call['args'][1]
        namespace_name = None
        if namespace_arg.get('type') == K.Ident:
            namespace_name = namespace_arg['name']
        elif namespace_arg.get('type') == K.Member:
            namespace_name = ".".join(namespace_arg['path'])
        else:
            fail("'from' namespace argument must be an identifier")
        if not namespace_name:
            fail("'from' namespace argument must be non-empty")

        target_call = None
        if target_arg.get('type') == K.Call:
            target_call = target_arg
        elif (target_arg.get('type') == K.Chain and len(target_arg['chain']) == 1
              and target_arg['chain'][0].get('type') == K.Call):
            target_call = target_arg['chain'][0]
        if target_call is None:
            fail("'from' second argument must be a call expression")

        replacement = {'type': K.Call, 'name': target_call['name'], 'args': list(target_call['args'])}
        if 'loc' in target_call:
            replacement['loc'] = target_call['loc']
        if target_call.get('kwargs') is not None:
            replacement['kwargs'] = dict(target_call['kwargs'])
        if target_call.get('_mixedArgs'):
            # from() rebuilds the call, so the mixed-form mark of the target
            # call has to be carried over explicitly (engine S002 on alpha at
            # 2:19 for from(synth, solid(#ff0000, color: #804020))).
            replacement['_mixedArgs'] = True
        replacement['namespace'] = {
            'name': namespace_name,
            'path': [namespace_name],
            'explicit': True,
            'source': "from",
            'resolved': namespace_name,
            'searchOrder': [namespace_name],
            'fromOverride': True,
        }
        return replacement

    def _transform_osc(self, call, name_token):
        order = ["type", "min", "max", "speed", "offset", "seed"]
        kwargs = call.get('kwargs')
        if kwargs is not None:
            for key in kwargs:
                if key not in _OSC_KWARG_KEYS:
                    raise self._parser_error_at(
                        "P003",
                        "osc() unknown parameter '" + key + "'",
                        name_token,
                        suffix=". Valid: type, min, max, speed, offset, seed",
                    )
        resolved = {}
        cursor = 0
        for param_name in order:
            if kwargs is not None and param_name in kwargs:
                resolved[param_name] = kwargs[param_name]
            elif cursor < len(call['args']):
                resolved[param_name] = call['args'][cursor]
                cursor += 1
            else:
                resolved[param_name] = None
        return {
            'type': K.Oscillator,
            'oscType': resolved['type'] if resolved['type'] is not None else ast.member_of("oscKind", "sine"),
            'min': resolved['min'] if resolved['min'] is not None else ast.number(0),
            'max': resolved['max'] if resolved['max'] is not None else ast.number(1),
            'speed': resolved['speed'] if resolved['speed'] is not None else ast.number(1),
            'offset': resolved['offset'] if resolved['offset'] is not None else ast.number(0),
            'seed': resolved['seed'] if resolved['seed'] is not None else ast.number(1),
            'loc': ast.loc(name_token.line, name_token.col),
        }

    def _transform_midi(self, call, name_token):
        order = ["channel", "mode", "min", "max", "sensitivity"]
        keyword_only = ["name", "id", "cc", "nrpn", "zone", "members"]
        valid = order + keyword_only
        args = call['args']
        kwargs = call.get('kwargs') or {}
        if len(args) > len(order):
            raise self._parser_error_at("P003", "midi() name, id, cc, nrpn, zone and members are keyword-only", name_token)
        for key in kwargs:
            if key not in valid:
                raise self._parser_error_at(
                    "P003",
                    "midi() unknown parameter '%s'" % key,
                    name_token,
                    suffix=". Valid: %s" % ", ".join(valid),
                )

        defaults = {
            'mode': ast.member_of("midiMode", "velocity"),
            'min': ast.number(0),
            'max': ast.number(1),
            'sensitivity': ast.number(1),
        }
        resolved = {}
        pos_cursor = 0
        for param_name in order:
            if param_name in kwargs:
                resolved[param_name] = kwargs[param_name]
            elif pos_cursor < len(args):
                resolved[param_name] = args[pos_cursor]
                pos_cursor += 1
            elif param_name in defaults:
                resolved[param_name] = defaults[param_name]
        if pos_cursor < len(args):
            raise self._parser_error_at("P003", "midi() has an excess positional argument", name_token)

        channel = resolved.get('channel')
        if channel is None and "zone" not in kwargs:
            raise self._parser_error_at("P003", "midi() requires 'channel' or 'zone' argument", name_token)
        if channel is not None and 'zone' in kwargs:
            raise self._parser_error_at("P003", "midi() 'channel' and 'zone' are mutually exclusive", name_token)
        if 'members' in kwargs and 'zone' not in kwargs:
            raise self._parser_error_at("P003", "midi() 'members' requires 'zone'", name_token)
        if 'id' in kwargs and 'name' not in kwargs:
            raise self._parser_error_at("P003", "midi() 'id' requires readable 'name'", name_token)
        for param_name in ("name", "id"):
            if param_name not in kwargs:
                continue
            value = kwargs[param_name]
            if value.get('type') != K.String:
                raise self._parser_error_at("P003", "midi() '%s' requires a quoted string" % param_name, name_token)
            if not value.get('value'):
                raise self._parser_error_at("P003", "midi() '%s' must not be empty" % param_name, name_token)

        node = {
            'type': K.Midi,
            'mode': resolved['mode'],
            'min': resolved['min'],
            'max': resolved['max'],
            'sensitivity': resolved['sensitivity'],
            'loc': ast.loc(name_token.line, name_token.col),
        }
        if channel is not None:
            node["channel"] = channel
        for param_name in keyword_only:
            if param_name in kwargs:
                node[param_name] = kwargs[param_name]
        return node

    def _transform_audio(self, call, name_token):
        order = ["band", "min", "max"]
        keyword_only = ["channel", "name", "id"]
        valid = order + keyword_only
        args = call['args']
        kwargs = call.get('kwargs') or {}
        if len(args) > len(order):
            raise self._parser_error_at("P003", "audio() channel, name and id are keyword-only", name_token)
        for key in kwargs:
            if key not in valid:
                raise self._parser_error_at(
                    "P003",
                    "audio() unknown parameter '%s'" % key,
                    name_token,
                    suffix=". Valid: %s" % ", ".join(valid),
                )

        defaults = {'min': ast.number(0), 'max': ast.number(1)}
        resolved = {}
        pos_cursor = 0
        for param_name in order:
            if param_name in kwargs:
                resolved[param_name] = kwargs[param_name]
            elif pos_cursor < len(args):
                resolved[param_name] = args[pos_cursor]
                pos_cursor += 1
            elif param_name in defaults:
                resolved[param_name] = defaults[param_name]
        if pos_cursor < len(args):
            raise self._parser_error_at("P003", "audio() has an excess positional argument", name_token)

        band = resolved.get('band')
        if band is None:
            raise self._parser_error_at("P003", "audio() requires 'band' argument", name_token)
        if 'id' in kwargs and 'name' not in kwargs:
            raise self._parser_error_at("P003", "audio() 'id' requires readable 'name'", name_token)
        if 'name' in kwargs and 'channel' not in kwargs:
            raise self._parser_error_at("P003", "audio() selected device requires both 'name' and 'channel'", name_token)
        for param_name in ("name", "id"):
            if param_name not in kwargs:
                continue
            value = kwargs[param_name]
            if value.get('type') != K.String:
                raise self._parser_error_at("P003", "audio() '%s' requires a quoted string" % param_name, name_token)
            if not value.get('value'):
                raise self._parser_error_at("P003", "audio() '%s' must not be empty" % param_name, name_token)

        node = {
            'type': K.Audio,
            'band': band,
            'min': resolved['min'],
            'max': resolved['max'],
            'loc': ast.loc(name_token.line, name_token.col),
        }
        for param_name in keyword_only:
            if param_name in kwargs:
                node[param_name] = kwargs[param_name]
        return node

    @staticmethod
    def _resolve_param(call, name, index, dflt):
        # kwarg if present, else positional by index, else default (reference/01 §7).
        kwargs = call.get('kwargs')
        if kwargs is not None and name in kwargs:
            return kwargs[name]
        if index < len(call['args']):
            return call['args'][index]
        return dflt

    # --- expressions (reference/01 §4.4/§4.5) ---------------------------

    # Runtime operand nodes: they carry no parse-time value, so they must
    # survive as AST nodes instead of being folded into a `Number`.
    _RUNTIME_OPERAND_TYPES = frozenset([K.Random, K.Binary, K.Unary, K.Member])

    @classmethod
    def _is_deferred(cls, node):
        """True when an arithmetic operand is a runtime value, not a literal.

        reference/01 §4.4 folds `+ - * /` at parse time and raises
        `P001 Expected number` for an operand that is not a Number, keeping
        `Random`/`Binary`/`Unary` as nodes.  W26 Phase 1 scene composition
        writes arithmetic over runtime values -- the canonical
        `1.7 * cos(i.index / i.count)` -- so a dotted member (`i.index`,
        `i.pos`, `i.count`) and a call that carries such a value are runtime
        operands too and yield a `Binary`/`Unary` node.  Operands that stay
        literals (`1 + speed`, `1 + o0`, `1 + [1, 2]`, `diagProbe() + 1`,
        `snoise(1, 2, 3) + map(0.5, [0, 1], [0, 10])`) are still
        `P001 Expected number`.
        """
        if not isinstance(node, dict):
            return False
        if node.get('type') == K.Member:
            return cls._is_runtime_member(node)
        if node.get('type') in cls._RUNTIME_OPERAND_TYPES:
            return True
        if node.get('type') == K.Call:
            return cls._call_has_runtime_arg(node)
        return False

    @staticmethod
    def _is_runtime_member(node):
        """True when a dotted member is a runtime binder field, not an enum leaf.

        An enum member (`palette.red`, `oscKind.tri`) names an integer leaf of
        the enum tree and is still NOT a numeric literal, so a fold over it
        stays `P001 Expected number` (reference/01 §4.4).  Only a non-enum
        dotted path is a runtime binder field.
        """
        path = node.get('path') or []
        return not (path and enums.try_get_head(path[0]) is not None)

    @classmethod
    def _call_has_runtime_arg(cls, call):
        return (any(cls._contains_runtime(a) for a in (call.get('args') or []))
                or any(cls._contains_runtime(v)
                       for v in (call.get('kwargs') or {}).values()))

    @staticmethod
    def _own_operand(node):
        """Give a deferred operand its own `args`/`kwargs`/`elements` containers.

        A runtime operand is embedded in a `Binary`/`Unary` node while the same
        `Call`/`Member` object may still be attached elsewhere in the AST, so
        rebind the containers instead of letting later edits alias through.
        """
        if not isinstance(node, dict):
            return node
        owned = dict(node)
        for field in ('args', 'elements'):
            if isinstance(owned.get(field), list):
                owned[field] = list(owned[field])
        if isinstance(owned.get('kwargs'), dict):
            owned['kwargs'] = dict(owned['kwargs'])
        return owned

    @classmethod
    def _contains_runtime(cls, node):
        if isinstance(node, list):
            return any(cls._contains_runtime(item) for item in node)
        if not isinstance(node, dict):
            return False
        t = node.get('type')
        if t == K.Member:
            return cls._is_runtime_member(node)
        if t in cls._RUNTIME_OPERAND_TYPES:
            return True
        if t == K.Call:
            return cls._call_has_runtime_arg(node)
        if t == K.ArrayLiteral:
            return cls._contains_runtime(node.get('elements') or [])
        return False

    def _parse_additive(self):
        node = self._parse_multiplicative()
        while self._peek().type == T.PLUS or self._peek().type == T.MINUS:
            op = self._advance().type
            right = self._parse_multiplicative()
            if self._is_deferred(node) or self._is_deferred(right):
                deferred = {'type': K.Binary, 'op': '+' if op == T.PLUS else '-',
                            'left': self._own_operand(node), 'right': self._own_operand(right)}
                if isinstance(node, dict) and node.get('loc') is not None:
                    deferred['loc'] = node['loc']
                node = deferred
                continue
            l = self._to_number(node)
            r = self._to_number(right)
            node = ast.number(l + r if op == T.PLUS else l - r, node.get('loc'))
        return node

    _MUL_OPS = {T.STAR: '*', T.SLASH: '/', T.PERCENT: '%'}

    def _parse_multiplicative(self):
        node = self._parse_unary()
        while self._peek().type in self._MUL_OPS:
            op = self._advance().type
            right = self._parse_unary()
            if self._is_deferred(node) or self._is_deferred(right):
                deferred = {'type': K.Binary, 'op': self._MUL_OPS[op],
                            'left': self._own_operand(node), 'right': self._own_operand(right)}
                if isinstance(node, dict) and node.get('loc') is not None:
                    deferred['loc'] = node['loc']
                node = deferred
                continue
            l = self._to_number(node)
            r = self._to_number(right)
            if op == T.STAR:
                value = l * r
            elif op == T.PERCENT:
                # Truncating remainder (JS/Rust `%`), NOT Python floored `%`:
                # -7 % 3 == -1 and 7 % -3 == 1. `x % 0` stays deferred as a
                # Binary node instead of folding to ZeroDivisionError/NaN.
                if r == 0:
                    deferred = {'type': K.Binary, 'op': '%',
                                'left': self._own_operand(node), 'right': self._own_operand(right)}
                    if isinstance(node, dict) and node.get('loc') is not None:
                        deferred['loc'] = node['loc']
                    node = deferred
                    continue
                try:
                    value = math.fmod(l, r)
                except ValueError:
                    # fmod(inf, n) raises; JS `Infinity % n` is NaN.
                    value = math.nan
            elif r == 0:
                value = (math.nan if l == 0 or math.isnan(l) else
                         math.copysign(math.inf, math.copysign(1, l) * math.copysign(1, r)))
            else:
                value = l / r
            node = ast.number(value, node.get('loc'))
        return node

    def _parse_unary(self):
        if self._peek().type == T.PLUS or self._peek().type == T.MINUS:
            sign = self._advance()
            self._count_nesting(sign)
            try:
                val = self._parse_unary()
            finally:
                self._nest_depth -= 1
            if sign.type == T.PLUS:
                return val
            if self._is_deferred(val):
                deferred = {'type': K.Unary, 'op': '-', 'arg': self._own_operand(val)}
                if isinstance(val, dict) and val.get('loc') is not None:
                    deferred['loc'] = val['loc']
                return deferred
            return ast.number(-self._to_number(val), val.get('loc') if isinstance(val, dict) else None)
        return self._parse_primary()

    def _count_nesting(self, token):
        """Take one nesting step for a unary sign or an open argument list.

        The 2.x frontend rejects the step past 512 with P001 located at the
        token that would take it, which is why the check runs before the sign
        is folded.  Callers release the step with ``self._nest_depth -= 1``.
        """
        if self._nest_depth + 1 > _MAX_UNARY_SIGNS:
            raise self._parser_error_at(
                "P001", "Maximum nesting of %d exceeded" % _MAX_UNARY_SIGNS, token)
        self._nest_depth += 1

    def _to_number(self, node):
        if isinstance(node, dict) and node.get('type') == K.Number:
            return node['value']
        pos = getattr(node, 'position', None) if node is not None else None
        loc = {}
        if isinstance(node, dict) and node.get('type') not in (K.Ident, K.Call):
            candidate = node.get('loc')
            if isinstance(candidate, dict):
                loc = candidate
        raise self._parser_error(
            'P001',
            'Expected number',
            token={
                'position': pos,
                'line': loc.get('line'),
                'col': loc.get('column', loc.get('col'))
            }
        )

    def _parse_primary(self):
        token = self._peek()
        tt = token.type
        if tt == T.NUMBER:
            self._advance()
            nxt = self._peek()
            if (nxt is not None and nxt.type == T.NUMBER
                    and nxt.lexeme.startswith('.') and nxt.line == token.line
                    and nxt.col == token.col + len(token.lexeme)):
                # `1.2.3` lexes as NUMBER '1.2' + NUMBER '.3' (the reference grammar's
                # NUMBER cannot absorb a second '.'); reject the glued run as one
                # malformed literal, reported at its first fragment.
                literal = token.lexeme
                while (nxt is not None and nxt.type == T.NUMBER
                       and nxt.lexeme.startswith('.')
                       and nxt.line == token.line
                       and nxt.col == token.col + len(literal)):
                    literal += nxt.lexeme
                    self._advance()
                    nxt = self._peek()
                raise self._parser_error_at(
                    "P001", "Malformed number literal '%s'" % literal, token)
            return ast.number(_parse_float_js(token.lexeme), ast.loc(token.line, token.col))
        if tt == T.STRING:
            self._advance()
            return {'type': K.String, 'value': token.lexeme}
        if tt == T.HEX:
            self._advance()
            node = _parse_hex(token.lexeme)
            node['loc'] = ast.loc(token.line, token.col)
            return node
        if tt == T.LBRACKET:
            sl = token.line
            sc = token.col
            self._advance()
            elements = []
            # Comments are collected before the first element, after every
            # element, and after every COMMA; they never create or remove an
            # element.  A COMMA immediately before `]` is the optional trailing
            # comma, but an elided element (`[,]`, `[1,,2]`) stays an error.
            self._collect_comments()
            if self._peek().type != T.RBRACKET:
                elements.append(self._parse_arg())
                self._collect_comments()
                while self._peek().type == T.COMMA:
                    self._advance()
                    self._collect_comments()
                    if self._peek().type == T.RBRACKET:
                        break
                    elements.append(self._parse_arg())
                    self._collect_comments()
            if self._peek().type != T.RBRACKET:
                t = self._peek()
                raise self._parser_error_at("P001", "Expected ']'", t)
            self._advance()
            return {'type': K.ArrayLiteral, 'elements': elements, 'loc': ast.loc(sl, sc)}
        if tt == T.FUNC:
            self._advance()
            return {'type': K.Func, 'src': token.lexeme}
        if tt == T.TRUE:
            self._advance()
            return {'type': K.Boolean, 'value': True, 'loc': ast.loc(token.line, token.col)}
        if tt == T.FALSE:
            self._advance()
            return {'type': K.Boolean, 'value': False, 'loc': ast.loc(token.line, token.col)}
        if tt == T.IDENT:
            # Math.PI
            nxt = self._token_at(self._current + 1)
            nxt2 = self._token_at(self._current + 2)
            if (token.lexeme == "Math" and nxt is not None and nxt.type == T.DOT
                    and nxt2 is not None and nxt2.type == T.IDENT and nxt2.lexeme == "PI"):
                self._advance()
                self._advance()
                self._advance()
                return ast.number(3.141592653589793, ast.loc(token.line, token.col))
            if token.lexeme in RANDOM_FUNCTIONS and nxt is not None and nxt.type == T.LPAREN:
                call = self._parse_call()
                node = {'type': K.Random, 'fn': call['name'], 'args': call['args'], 'loc': call['loc']}
                if 'kwargs' in call:
                    node['kwargs'] = call['kwargs']
                return node
            # member-then-call OR direct call -> parse as chain (expression context)
            if (nxt is not None and nxt.type == T.LPAREN) or self._has_call_after_dot(self._current):
                chain = self._parse_chain("expression")
                return chain[0] if len(chain) == 1 else {'type': K.Chain, 'chain': chain}
            # dotted member path
            self._advance()
            path = [token.lexeme]
            while self._peek().type == T.DOT:
                if self._part_let_tail_dot(self._current):
                    break
                nxt = self._token_at(self._current + 1)
                if nxt is None:
                    break
                after = self._token_at(self._current + 2)
                if after is not None and after.type == T.LPAREN:
                    break  # dot begins a call
                if nxt.type not in _MEMBER_TOKENS:
                    raise self._parser_error_at("P001", "Expected identifier after '.'", nxt)
                self._advance()  # consume '.'
                self._advance()  # consume segment
                path.append(nxt.lexeme)
            if len(path) > 1:
                return {'type': K.Member, 'path': path}
            # Private source position for structured diagnostics; the public
            # AST shape is unchanged (non-enumerable in the reference).
            ident = _MetaNode({'type': K.Ident, 'name': path[0]})
            ident.position = {'line': token.line, 'column': token.col}
            return ident
        if tt == T.OUTPUT_REF:
            self._advance()
            return {'type': K.OutputRef, 'name': token.lexeme}
        if tt == T.SOURCE_REF:
            self._advance()
            return {'type': K.SourceRef, 'name': token.lexeme}
        if tt == T.VOL_REF:
            self._advance()
            return {'type': K.VolRef, 'name': token.lexeme}
        if tt == T.GEO_REF:
            self._advance()
            return {'type': K.GeoRef, 'name': token.lexeme}
        if tt == T.XYZ_REF:
            self._advance()
            return {'type': K.XyzRef, 'name': token.lexeme}
        if tt == T.VEL_REF:
            self._advance()
            return {'type': K.VelRef, 'name': token.lexeme}
        if tt == T.RGBA_REF:
            self._advance()
            return {'type': K.RgbaRef, 'name': token.lexeme}
        if tt == T.MESH_REF:
            self._advance()
            return {'type': K.MeshRef, 'name': token.lexeme}
        if tt == T.LPAREN:
            self._advance()
            expr = self._parse_additive()
            self._expect(T.RPAREN, "Expect ')'")
            return expr
        raise self._parser_error_at("P001", "Unexpected token " + token.type, token)

    def _has_call_after_dot(self, index):
        i = index + 1
        t = self._token_at(i)
        if t is None or t.type != T.DOT:
            return False
        while self._token_at(i) is not None and self._token_at(i).type == T.DOT:
            if self._part_let_tail_dot(i):
                return False
            seg_token = self._token_at(i + 1)
            if seg_token is None or seg_token.type not in _MEMBER_TOKENS:
                return False
            i += 2
        t = self._token_at(i)
        return t is not None and t.type == T.LPAREN


# --- module helpers (reference/01 §5, §4.5) -----------------------------

def _parse_hex(lexeme):
    """HEX -> Color (reference/01 §5). int(pair,16)/255 in double."""
    hex_ = lexeme[1:]
    a = 1.0
    if len(hex_) == 3:
        r = _hex_pair(hex_[0] + hex_[0])
        g = _hex_pair(hex_[1] + hex_[1])
        b = _hex_pair(hex_[2] + hex_[2])
    elif len(hex_) == 6:
        r = _hex_pair(hex_[0:2])
        g = _hex_pair(hex_[2:4])
        b = _hex_pair(hex_[4:6])
    else:  # length 8
        r = _hex_pair(hex_[0:2])
        g = _hex_pair(hex_[2:4])
        b = _hex_pair(hex_[4:6])
        a = _hex_pair(hex_[6:8]) / 255.0
    return {'type': 'Color', 'value': [r / 255.0, g / 255.0, b / 255.0, a]}


def _hex_pair(pair):
    return int(pair, 16)


def _parse_float_js(lexeme):
    """JS parseFloat on a number lexeme (`12`, `3.5`, `.5`, `1e-3`, `2.5e+2`).

    The lexer emits at most one `.` and, at most, one well-formed exponent, so a
    plain `float()` matches `parseFloat` for every lexeme the lexer produces.
    """
    return float(lexeme)
