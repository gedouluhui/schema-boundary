"""OpenAPI 3 request-body extraction for the bounded schema comparer."""
import re
import time

from .engine import compare
from .io import InputError, Unsupported, preflight
from .schema import ReferenceBudget, ReferenceLimit, resolve_json_pointer


def _request_body(document, method, path, *, budget):
    if type(method) is not str or not method:
        raise InputError('OpenAPI method must be a nonempty string')
    if type(path) is not str or not path.startswith('/'):
        raise InputError('OpenAPI path must be a nonempty string beginning with /')
    if type(document) is not dict:
        raise InputError('OpenAPI document must be an object')
    paths = document.get('paths')
    if type(paths) is not dict:
        raise InputError('request body absent: document has no paths')
    path_item = paths.get(path)
    if type(path_item) is not dict:
        raise InputError('request body absent: operation does not exist')
    operation = path_item.get(method.lower())
    if type(operation) is not dict or 'requestBody' not in operation:
        raise InputError('request body absent: operation has no requestBody')
    body = operation['requestBody']
    active = set()
    while True:
        budget.charge()
        if type(body) is not dict:
            raise InputError('request body absent: requestBody must be an object')
        if '$ref' not in body:
            return body
        try:
            body, pointer = resolve_json_pointer(body['$ref'], document, budget=budget)
        except ReferenceLimit:
            raise
        except Unsupported as exc:
            raise InputError('request body reference unavailable: ' + str(exc)) from exc
        if pointer in active:
            raise InputError('request body reference cycle exceeds bounded resolution')
        budget.expand()
        active.add(pointer)


def extract_request_body_schema(document, *, method, path, deadline=None):
    """Return the sole request-body schema, rejecting absent or ambiguous input."""
    budget = ReferenceBudget(deadline)
    budget.charge()
    preflight(document)
    budget.charge()
    body = _request_body(document, method, path, budget=budget)
    content = body.get('content')
    if type(content) is not dict:
        raise InputError('request body absent: requestBody has no content')
    candidates = [media['schema'] for media in content.values()
                  if type(media) is dict and 'schema' in media]
    if not candidates:
        raise InputError('request body absent: no media type has a schema')
    if len(candidates) != 1:
        raise InputError('ambiguous request body: multiple media types have schemas')
    budget.charge()
    return candidates[0]


def _validate_openapi_version(document):
    version = document.get('openapi') if type(document) is dict else None
    if type(version) is not str or re.fullmatch(r'3\.[01]\.[0-9]+', version) is None:
        raise InputError('unsupported OpenAPI version: ' + (version if type(version) is str else 'missing or invalid'))


def _ref_siblings(document):
    version = document.get('openapi') if type(document) is dict else None
    return 'ignore' if type(version) is str and version.startswith('3.0.') else 'conjunctive'


def compare_openapi(old, new, *, method, path, domain=None, timeout_ms=5000,
                    rlimit=2000000):
    """Compare OLD -> NEW request bodies while preserving normal compare exits."""
    deadline = time.monotonic() + timeout_ms / 1000 if type(timeout_ms) is int and timeout_ms > 0 else time.monotonic()

    def load():
        _validate_openapi_version(old)
        _validate_openapi_version(new)
        return (
            extract_request_body_schema(old, method=method, path=path, deadline=deadline),
            extract_request_body_schema(new, method=method, path=path, deadline=deadline),
        )

    return compare(
        None,
        None,
        domain=domain,
        timeout_ms=timeout_ms,
        rlimit=rlimit,
        source_reference_root=old,
        target_reference_root=new,
        _deadline=deadline,
        _loader=load,
        _source_ref_siblings=_ref_siblings(old),
        _target_ref_siblings=_ref_siblings(new),
    )
