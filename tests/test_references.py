import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator

from schema_boundary.domain import Domain
from schema_boundary.engine import compare
from schema_boundary.io import Unsupported, read_json
from schema_boundary.proof import replay_unsat

FIXTURES = Path(__file__).resolve().parent / 'fixtures'


class ReferenceTests(unittest.TestCase):
    def test_nested_escaped_refs_compile_and_replay(self):
        schema = read_json(FIXTURES / 'nested-ref.json')
        result = compare(schema, False)
        self.assertEqual(result['status'], 'counterexample')
        witness = result['witness']
        self.assertTrue(Draft202012Validator(schema).is_valid(witness))
        self.assertGreaterEqual(witness['value'], 2)
        self.assertTrue(result['verification']['roundtrip_checked'])

    def test_percent_decoded_pointer_is_local(self):
        schema = read_json(FIXTURES / 'percent-pointer.json')
        result = compare(schema, False)
        self.assertEqual(result['status'], 'counterexample')
        self.assertEqual(result['witness'], 'ok')

    def test_ref_siblings_are_conjunctive(self):
        schema = read_json(FIXTURES / 'sibling-ref.json')
        result = compare(schema, {'type': 'integer'})
        self.assertEqual(result['status'], 'bounded-compatible')
        self.assertNotIn('$ref', json.dumps(result['proof']['source']))
        self.assertNotIn('$defs', json.dumps(result['proof']['source']))
        self.assertTrue(replay_unsat(result['proof'], timeout_ms=1000))

    def test_boolean_ref_target_keeps_false_semantics(self):
        result = compare({'$defs': {'never': False}, '$ref': '#/$defs/never'}, True)
        self.assertEqual(result['status'], 'empty-source')
        result = compare({'$defs': {'all': True}, '$ref': '#/$defs/all', 'type': 'integer'}, False)
        self.assertEqual(result['status'], 'counterexample')

    def test_missing_external_malformed_and_cyclic_refs_are_classified(self):
        cases = (
            ('missing-ref.json', 'missing local reference'),
            ('external-ref.json', 'external reference'),
            ('malformed-ref.json', 'malformed reference'),
            ('recursive-ref.json', 'cyclic-over-budget'),
        )
        for filename, classification in cases:
            with self.subTest(filename=filename):
                result = compare(read_json(FIXTURES / filename), True)
                self.assertEqual(result['status'], 'unknown')
                self.assertIn(classification, result['reason'])
                self.assertIsNone(result['witness'])

    def test_unsupported_keywords_in_unused_definitions_fail_closed(self):
        result = compare({'$defs': {'unused': {'pattern': 'x'}}, 'type': 'integer'}, True)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('unsupported keyword', result['reason'])

    def test_wrong_dialect_in_unused_definitions_fails_closed(self):
        result = compare({'$defs': {'unused': {'$schema': 'http://json-schema.org/draft-04/schema#'}}, 'type': 'integer'}, True)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('only Draft 2020-12', result['reason'])

    def test_invalid_unused_definition_is_still_an_input_error(self):
        result = compare({'$defs': {'unused': {'minLength': -1}}, 'type': 'integer'}, True)
        self.assertEqual(result['status'], 'error')
        self.assertIn('invalid Draft 2020-12 schema', result['reason'])

    def test_non_string_ref_is_malformed(self):
        result = compare({'$ref': 7}, True)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('malformed reference', result['reason'])

    def test_acyclic_reference_work_is_bounded(self):
        defs = {str(i): {'$ref': '#/$defs/' + str(i + 1)} for i in range(130)}
        defs['130'] = True
        result = compare({'$defs': defs, '$ref': '#/$defs/0'}, True)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('reference expansion exceeds', result['reason'])

    def test_reference_resolution_obeys_deadline(self):
        from schema_boundary.schema import resolve_schema
        with self.assertRaisesRegex(Unsupported, 'total_deadline'):
            resolve_schema({'$ref': '#'}, deadline=time.monotonic() - 1)

    def test_reference_parser_checks_deadline_during_scan(self):
        from schema_boundary.schema import resolve_json_pointer
        with patch('schema_boundary.schema.time.monotonic', side_effect=[0.0, 2.0]):
            with self.assertRaisesRegex(Unsupported, 'total_deadline'):
                resolve_json_pointer('#/a', {'a': True}, deadline=1.0)

    def test_overlong_reference_is_rejected_by_explicit_length_budget(self):
        result = compare({'$ref': '#/' + 'a' * 1_000_000}, True)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('reference length exceeds', result['reason'])
        self.assertEqual(result['limits']['max_ref_length'], 8192)
        self.assertEqual(result['limits']['max_ref_nodes'], 128)
        self.assertIsNone(result['witness'])

    def test_reference_pointer_node_budget_is_explicit(self):
        result = compare({'$ref': '#/' + '/'.join(['a'] * 129)}, True)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('reference node budget exceeds', result['reason'])

    def test_reference_pointer_node_budget_accepts_exact_boundary(self):
        from schema_boundary.schema import resolve_json_pointer
        with self.assertRaisesRegex(Unsupported, 'missing local reference'):
            resolve_json_pointer('#/' + '/'.join(['a'] * 128), {})

    def test_reference_scanning_debits_shared_work_budget(self):
        key = 'a' * 300
        schema = {
            '$defs': {key: True},
            'allOf': [{'$ref': '#/$defs/' + key} for _ in range(100)],
        }
        result = compare(schema, True)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('reference resolution exceeds 25000 work units', result['reason'])

    def test_array_indices_use_ascii_digits_and_fail_closed(self):
        from schema_boundary.schema import resolve_json_pointer
        root = [False, True]
        self.assertEqual(resolve_json_pointer('#/1', root)[0], True)
        for token in ('01', '١', '²', '-1', '+1', '-'):
            with self.subTest(token=token):
                try:
                    resolve_json_pointer('#/' + token, root)
                except Unsupported as exc:
                    self.assertIn('malformed reference', str(exc))
                    self.assertIn('array index', str(exc))
                except Exception as exc:
                    self.fail('raw ' + type(exc).__name__ + ' escaped reference classification')
                else:
                    self.fail('invalid array index resolved')
        with self.assertRaisesRegex(Unsupported, 'missing local reference'):
            resolve_json_pointer('#/2', root)
        with self.assertRaisesRegex(Unsupported, 'missing local reference'):
            resolve_json_pointer('#/0', [])
        try:
            resolve_json_pointer('#/' + '9' * 5000, [True])
        except Unsupported as exc:
            self.assertIn('missing local reference', str(exc))
        except Exception as exc:
            self.fail('raw ' + type(exc).__name__ + ' escaped large-index classification')
        else:
            self.fail('out-of-range large array index resolved')

    def test_reference_resolved_domain_uses_referenced_keys(self):
        schema = {
            '$defs': {'request': {'type': 'object', 'required': ['query'], 'properties': {'query': {'type': 'string'}}}},
            '$ref': '#/$defs/request',
        }
        result = compare(schema, {'type': 'object', 'required': ['query', 'region']}, domain=Domain(extra_keys=()))
        self.assertEqual(result['status'], 'counterexample')
        self.assertEqual(result['witness'], {'query': ''})


if __name__ == '__main__':
    unittest.main()
