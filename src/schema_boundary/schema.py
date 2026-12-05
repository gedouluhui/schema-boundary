"""Bounded local Draft 2020-12 references and supported-keyword checks."""
import time
from copy import deepcopy
from urllib.parse import unquote_to_bytes

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from .io import InputError, Unsupported, integral_decimals, preflight

ANNOTATIONS = {'title','description','$comment','default','examples','deprecated','readOnly','writeOnly'}
SUPPORTED = ANNOTATIONS | {'$schema','type','const','enum','minimum','maximum','exclusiveMinimum','exclusiveMaximum','multipleOf',
    'minLength','maxLength','minItems','maxItems','items','properties','required','additionalProperties','minProperties','maxProperties',
    'allOf','anyOf','oneOf','not'}

MAX_REF_EXPANSIONS = 128
MAX_REF_WORK_UNITS = 25000
MAX_REF_LENGTH = 8192
MAX_REF_NODES = 128


class ReferenceLimit(Unsupported):
    """A reference exceeded a deterministic work, size, or deadline budget."""


def _check_deadline(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise ReferenceLimit('total_deadline')


class ReferenceBudget:
    def __init__(self, deadline):
        self.deadline = deadline
        self.work = 0
        self.expansions = 0

    def charge(self, amount=1):
        _check_deadline(self.deadline)
        self.work += amount
        if self.work > MAX_REF_WORK_UNITS:
            raise ReferenceLimit('reference resolution exceeds 25000 work units')

    def expand(self):
        self.charge()
        self.expansions += 1
        if self.expansions > MAX_REF_EXPANSIONS:
            raise ReferenceLimit('reference expansion exceeds 128 local $ref expansions')


def _array_index(token, size):
    if token == '0':
        if size == 0:
            raise Unsupported('missing local reference: JSON Pointer does not exist')
        return 0
    if not token or token[0] not in '123456789' or any(c not in '0123456789' for c in token):
        raise Unsupported('malformed reference: invalid array index in JSON Pointer')
    if len(token) > len(str(size)):
        raise Unsupported('missing local reference: JSON Pointer does not exist')
    index = int(token)
    if index >= size:
        raise Unsupported('missing local reference: JSON Pointer does not exist')
    return index


def resolve_json_pointer(reference, root, *, deadline=None, budget=None):
    """Resolve one local URI-fragment JSON Pointer without network access."""
    if type(reference) is not str:
        raise Unsupported('malformed reference: $ref must be a string')
    budget = budget or ReferenceBudget(deadline)
    budget.charge()
    if len(reference) > MAX_REF_LENGTH:
        raise ReferenceLimit(f'reference length exceeds {MAX_REF_LENGTH} characters')
    if reference == '':
        reference = '#'
    if not reference.startswith('#'):
        raise Unsupported('external reference: only same-document fragments are supported')
    if reference == '#':
        return root, ()
    if not reference.startswith('#/'):
        raise Unsupported('malformed reference: expected a local JSON Pointer fragment')

    fragment = reference[1:]
    index = 0
    while index < len(fragment):
        budget.charge()
        if fragment[index] == '%':
            if index + 2 >= len(fragment) or any(c not in '0123456789abcdefABCDEF' for c in fragment[index + 1:index + 3]):
                raise Unsupported('malformed reference: invalid percent escape')
            index += 3
        else:
            index += 1
    budget.charge()
    try:
        pointer = unquote_to_bytes(fragment).decode('utf8')
    except UnicodeError as exc:
        raise Unsupported('malformed reference: fragment is not UTF8') from exc

    budget.charge()
    if pointer.count('/') > MAX_REF_NODES:
        raise ReferenceLimit(f'reference node budget exceeds {MAX_REF_NODES} tokens')
    tokens = []
    for token in pointer[1:].split('/'):
        decoded = []
        index = 0
        while index < len(token):
            budget.charge()
            if token[index] != '~':
                decoded.append(token[index])
                index += 1
                continue
            if index + 1 >= len(token) or token[index + 1] not in '01':
                raise Unsupported('malformed reference: invalid JSON Pointer escape')
            decoded.append('~' if token[index + 1] == '0' else '/')
            index += 2
        tokens.append(''.join(decoded))

    value = root
    for token in tokens:
        budget.charge()
        if type(value) is dict and token in value:
            value = value[token]
        elif type(value) is list:
            value = value[_array_index(token, len(value))]
        else:
            raise Unsupported('missing local reference: JSON Pointer does not exist')
    return value, tuple(tokens)


class _Resolver:
    def __init__(self, root, deadline, ref_siblings):
        self.root = root
        self.deadline = deadline
        self.ref_siblings = ref_siblings
        self.budget = ReferenceBudget(deadline)

    def charge(self, amount=1):
        self.budget.charge(amount)

    def expand(self):
        self.budget.expand()

    def literal(self, value):
        self.charge()
        if type(value) is dict:
            for child in value.values():
                self.literal(child)
        elif type(value) is list:
            for child in value:
                self.literal(child)
        return deepcopy(value)

    def walk_ref(self, schema, active):
        target, pointer = resolve_json_pointer(schema['$ref'], self.root, budget=self.budget)
        if pointer in active:
            raise Unsupported('cyclic-over-budget: local $ref cycle cannot be finitely expanded')
        self.expand()
        active.add(pointer)
        try:
            return self.walk(target, active)
        finally:
            active.remove(pointer)

    def walk(self, schema, active):
        self.charge()
        if type(schema) is bool:
            return schema
        if type(schema) is not dict:
            raise InputError('schema must be an object or boolean')

        if '$ref' in schema and self.ref_siblings == 'ignore':
            return self.walk_ref(schema, active)

        # Definitions are checked even when unreachable, matching the fail-closed
        # treatment of unsupported keywords in other unreachable schema branches.
        if '$defs' in schema:
            definitions = schema['$defs']
            if type(definitions) is not dict:
                raise InputError('$defs requires an object')
            for child in definitions.values():
                validate_schema(self.walk(child, active))

        if '$ref' not in schema:
            result: dict[str, object] = {}
            for keyword, value in schema.items():
                if keyword == '$defs':
                    continue
                if keyword in ('allOf', 'anyOf', 'oneOf'):
                    if type(value) is not list:
                        raise InputError(keyword + ' requires an array')
                    result[keyword] = [self.walk(child, active) for child in value]
                elif keyword in ('not', 'items', 'additionalProperties'):
                    result[keyword] = self.walk(value, active)
                elif keyword == 'properties':
                    if type(value) is not dict:
                        raise InputError('properties requires an object')
                    result[keyword] = {key: self.walk(child, active) for key, child in value.items()}
                elif keyword in ('const', 'enum'):
                    result[keyword] = self.literal(value)
                else:
                    result[keyword] = self.literal(value)
            return result

        resolved = self.walk_ref(schema, active)
        siblings = {key: value for key, value in schema.items() if key not in ('$ref', '$defs')}
        sibling_schema = self.walk(siblings, active) if siblings else True

        if resolved is False:
            return False
        if resolved is True:
            return sibling_schema
        if sibling_schema is True:
            return resolved
        return {'allOf': [resolved, sibling_schema]}


def resolve_schema(schema, *, root=None, deadline=None, ref_siblings='conjunctive'):
    """Expand local ``$ref`` values under structural, work and time bounds.

    Draft 2020-12 siblings of ``$ref`` remain conjunctive. OpenAPI 3.0 reference
    objects use ``ref_siblings='ignore'``. ``$defs`` are source containers, not
    assertion keywords, and are omitted from the resolved schema.
    """
    if ref_siblings not in ('conjunctive', 'ignore'):
        raise InputError('ref_siblings must be conjunctive or ignore')
    document = schema if root is None else root
    _check_deadline(deadline)
    preflight(document)
    _check_deadline(deadline)
    resolved = _Resolver(document, deadline, ref_siblings).walk(schema, set())
    try:
        preflight(resolved)
    except InputError as exc:
        raise Unsupported('reference resolution exceeds 4000 structural nodes or depth 32') from exc
    return resolved


def strip_annotations(schema):
    """Return a schema copy without annotations in schema positions only."""
    if type(schema) is bool:
        return schema
    if type(schema) is not dict:
        raise InputError('schema must be an object or boolean')
    result: dict[str, object] = {}
    for keyword, value in schema.items():
        if keyword in ANNOTATIONS:
            continue
        if keyword in ('allOf', 'anyOf', 'oneOf'):
            if not isinstance(value, list):
                raise InputError(keyword+' requires an array')
            result[keyword] = [strip_annotations(child) for child in value]
        elif keyword in ('not', 'items', 'additionalProperties'):
            result[keyword] = strip_annotations(value)
        elif keyword == 'properties':
            if not isinstance(value, dict):
                raise InputError('properties requires an object')
            result[keyword] = {key: strip_annotations(child) for key, child in value.items()}
        else:
            result[keyword] = deepcopy(value)
    return result


def validate_schema(schema):
    preflight(schema)
    schema = integral_decimals(schema)
    keys: set = set()
    def literal(value):
        if isinstance(value,dict):
            keys.update(value)
            for child in value.values(): literal(child)
        elif isinstance(value,list):
            for child in value: literal(child)
    def walk(s,path):
        if type(s) is bool: return
        if type(s) is not dict: raise InputError('schema at '+path+' must be an object or boolean')
        unknown = set(s)-SUPPORTED
        if unknown: raise Unsupported('unsupported keyword at '+path+': '+','.join(sorted(unknown)))
        if '$schema' in s and s['$schema'] not in ('https://json-schema.org/draft/2020-12/schema','https://json-schema.org/draft/2020-12/schema#'):
            raise Unsupported('only Draft 2020-12 is supported')
        for keyword in ('allOf','anyOf','oneOf'):
            if keyword in s:
                if not isinstance(s[keyword],list): raise InputError(keyword+' requires an array')
                for i,child in enumerate(s[keyword]): walk(child,path+'/'+keyword+'/'+str(i))
        for keyword in ('not','items','additionalProperties'):
            if keyword in s: walk(s[keyword],path+'/'+keyword)
        if 'properties' in s:
            if not isinstance(s['properties'],dict): raise InputError('properties requires an object')
            keys.update(s['properties'])
            for key,child in s['properties'].items(): walk(child,path+'/properties/'+key)
        if 'required' in s:
            if not isinstance(s['required'],list) or any(type(k) is not str for k in s['required']): raise InputError('required must contain strings')
            keys.update(s['required'])
        if 'const' in s: literal(s['const'])
        if 'enum' in s: literal(s['enum'])
    walk(schema,'#')
    try: Draft202012Validator.check_schema(schema)
    except (SchemaError,TypeError,ValueError) as exc:
        path='/'.join(str(p).replace('~','~0').replace('/','~1') for p in getattr(exc,'path',[]))
        raise InputError('invalid Draft 2020-12 schema at /'+path) from exc
    return keys
