import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / 'examples'


class OpenAPITests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, '-m', 'schema_boundary', *map(str, args)],
            cwd=self.root,
            env={**os.environ, 'PYTHONPATH': str(ROOT / 'src')},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf8',
            timeout=30,
        )

    def document(self, **changes):
        value = {
            'openapi': '3.1.0',
            'paths': {'/search': {'post': {}}},
        }
        value.update(changes)
        return value

    def schema_document(self, version, schema, *, components=None):
        return self.document(
            openapi=version,
            components=components or {},
            paths={'/search': {'post': {'requestBody': {
                'content': {'application/json': {'schema': schema}},
            }}}},
        )

    def write_doc(self, name, document):
        path = self.root / name
        path.write_text(json.dumps(document), encoding='utf8')
        return path

    def test_two_version_fixture_reports_request_body_counterexample(self):
        out = self.root / 'openapi-case'
        result = self.cli(
            'compare-openapi', EXAMPLES / 'openapi-search-v1.json', EXAMPLES / 'openapi-search-v2.json',
            '--method', 'POST', '--path', '/search', '--output', out,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['status'], 'counterexample')
        self.assertEqual(report['witness'], {'query': ''})
        self.assertTrue(report['verification']['source_accepts'])
        self.assertFalse(report['verification']['target_accepts'])
        self.assertEqual(json.loads((out / 'witness.json').read_text()), report['witness'])
        self.assertEqual(json.loads((out / 'report.json').read_text()), report)

    def test_openapi_bounded_exit_policy_is_preserved(self):
        old = EXAMPLES / 'openapi-search-v1.json'
        result = self.cli('compare-openapi', old, old, '--method', 'post', '--path', '/search')
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'bounded-compatible')
        accepted = self.cli('compare-openapi', old, old, '--method', 'POST', '--path', '/search', '--accept-bounded')
        self.assertEqual(accepted.returncode, 0, accepted.stderr)

    def test_absent_request_body_is_reported(self):
        path = self.write_doc('absent.json', self.document())
        result = self.cli('compare-openapi', path, path, '--method', 'POST', '--path', '/search')
        self.assertEqual(result.returncode, 2, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['status'], 'error')
        self.assertIn('request body absent', report['reason'])

    def test_absent_operation_is_reported(self):
        path = self.write_doc('absent-operation.json', self.document())
        result = self.cli('compare-openapi', path, path, '--method', 'POST', '--path', '/missing')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('request body absent', json.loads(result.stdout)['reason'])

    def test_ambiguous_request_body_media_types_are_reported(self):
        document = self.document()
        document['paths']['/search']['post']['requestBody'] = {
            'content': {
                'application/json': {'schema': {'type': 'string'}},
                'application/problem+json': {'schema': {'type': 'object'}},
            }
        }
        path = self.write_doc('ambiguous.json', document)
        result = self.cli('compare-openapi', path, path, '--method', 'POST', '--path', '/search')
        self.assertEqual(result.returncode, 2, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['status'], 'error')
        self.assertIn('ambiguous request body', report['reason'])

    def test_python_absent_body_returns_error_report_like_compare(self):
        from schema_boundary.openapi import compare_openapi
        document = self.document()
        try:
            report = compare_openapi(document, document, method='POST', path='/search')
        except Exception as exc:
            self.fail('compare_openapi raised ' + type(exc).__name__ + ' instead of returning a report')
        self.assertEqual(report['status'], 'error')
        self.assertIn('request body absent', report['reason'])
        self.assertEqual(report['schema_version'], 1)
        self.assertIn('limits', report)
        self.assertIn('engines', report)
        self.assertIsNone(report['witness'])

    def test_python_ambiguous_body_returns_error_report_like_compare(self):
        from schema_boundary.openapi import compare_openapi
        document = self.schema_document('3.1.0', {'type': 'string'})
        document['paths']['/search']['post']['requestBody']['content']['application/problem+json'] = {
            'schema': {'type': 'object'},
        }
        try:
            report = compare_openapi(document, document, method='POST', path='/search')
        except Exception as exc:
            self.fail('compare_openapi raised ' + type(exc).__name__ + ' instead of returning a report')
        self.assertEqual(report['status'], 'error')
        self.assertIn('ambiguous request body', report['reason'])
        self.assertEqual(report['schema_version'], 1)
        self.assertIn('limits', report)
        self.assertIn('engines', report)

    def test_python_malformed_method_and_path_return_error_reports(self):
        from schema_boundary.openapi import compare_openapi
        document = self.schema_document('3.1.0', {'type': 'string'})
        for method, path in ((1, '/search'), ('POST', ['/search'])):
            with self.subTest(method=method, path=path):
                report = compare_openapi(document, document, method=method, path=path)
                self.assertEqual(report['status'], 'error')
                self.assertIn(report['reason'], (
                    'OpenAPI method must be a nonempty string',
                    'OpenAPI path must be a nonempty string beginning with /',
                ))
                self.assertIsNone(report['witness'])

    def test_openapi_30_reference_siblings_are_ignored(self):
        from schema_boundary.openapi import compare_openapi
        old = self.schema_document(
            '3.0.3',
            {'$ref': '#/components/schemas/Base', 'type': 'string'},
            components={'schemas': {'Base': {'type': 'integer'}}},
        )
        new = self.schema_document('3.0.3', {'type': 'string'})
        report = compare_openapi(old, new, method='POST', path='/search')
        self.assertEqual(report['status'], 'counterexample')
        self.assertIs(type(report['witness']), int)
        self.assertTrue(report['verification']['source_accepts'])
        self.assertFalse(report['verification']['target_accepts'])

    def test_openapi_31_reference_siblings_remain_conjunctive(self):
        from schema_boundary.openapi import compare_openapi
        old = self.schema_document(
            '3.1.0',
            {'$ref': '#/components/schemas/Base', 'type': 'string'},
            components={'schemas': {'Base': {'type': 'integer'}}},
        )
        new = self.schema_document('3.1.0', {'type': 'string'})
        report = compare_openapi(old, new, method='POST', path='/search')
        self.assertEqual(report['status'], 'empty-source')
        self.assertIn('Source has no instances', report['reason'])

    def test_unsupported_openapi_version_returns_clear_error_report(self):
        from schema_boundary.openapi import compare_openapi
        document = self.schema_document('3.2.0', True)
        try:
            report = compare_openapi(document, document, method='POST', path='/search')
        except Exception as exc:
            self.fail('compare_openapi raised ' + type(exc).__name__ + ' instead of returning a report')
        self.assertEqual(report['status'], 'error')
        self.assertIn('unsupported OpenAPI version', report['reason'])
        self.assertIn('3.2.0', report['reason'])

    def test_overlong_openapi_schema_reference_uses_length_budget(self):
        from schema_boundary.openapi import compare_openapi
        document = self.schema_document('3.1.0', {'$ref': '#/' + 'a' * 1_000_000})
        report = compare_openapi(document, document, method='POST', path='/search')
        self.assertEqual(report['status'], 'unknown')
        self.assertIn('reference length exceeds', report['reason'])

    def test_component_request_body_reference_is_resolved(self):
        from schema_boundary.openapi import extract_request_body_schema
        old = json.loads((EXAMPLES / 'openapi-search-v1.json').read_text(encoding='utf8'))
        schema = extract_request_body_schema(old, method='POST', path='/search')
        self.assertEqual(schema, {'$ref': '#/components/schemas/SearchRequest'})

    def test_openapi_extraction_shares_the_comparison_deadline(self):
        from schema_boundary.openapi import compare_openapi
        old = json.loads((EXAMPLES / 'openapi-search-v1.json').read_text(encoding='utf8'))

        def slow_extract(document, **kwargs):
            time.sleep(0.1)
            return True

        with patch('schema_boundary.openapi.extract_request_body_schema', side_effect=slow_extract):
            report = compare_openapi(old, old, method='POST', path='/search', timeout_ms=50)
        self.assertEqual(report['status'], 'unknown')
        self.assertEqual(report['reason'], 'total_deadline')

    def test_schema_reference_failures_keep_unknown_semantics(self):
        old = self.document()
        old['paths']['/search']['post']['requestBody'] = {
            'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Missing'}}}
        }
        path = self.write_doc('bad-schema-ref.json', old)
        result = self.cli('compare-openapi', path, path, '--method', 'POST', '--path', '/search')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'unknown')
        self.assertIn('missing local reference', json.loads(result.stdout)['reason'])


if __name__ == '__main__':
    unittest.main()
