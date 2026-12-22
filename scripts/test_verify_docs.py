"""验证源码声明定位与模型扩展的计数口径。"""

from pathlib import Path
import tempfile
import unittest

from verify_docs import is_declaration, model_providers


class DeclarationTest(unittest.TestCase):
    def test_java_declarations(self):
        for line, symbol in [
            ('public sealed class ContentBlock implements State', 'ContentBlock'),
            ('    public record CapabilitySurface(', 'CapabilitySurface'),
            ('    enum ExtensionPoint {', 'ExtensionPoint'),
            ('    private <T> Mono<T> saveStateAfterCallFailure(', 'saveStateAfterCallFailure'),
            ('    void missingOriginalOperationDoesNotProveCancellation() {',
             'missingOriginalOperationDoesNotProveCancellation'),
        ]:
            with self.subTest(line=line):
                self.assertTrue(is_declaration(line, symbol))

    def test_adjacent_lines_and_calls_are_not_declarations(self):
        for line in [
            '    @Override',
            '    // public Mono<Msg> call(List<Msg> msgs)',
            '    public Mono<Msg> callInternal(List<Msg> msgs) {',
            '        return call(msgs);',
            '        condition ? call(msgs) : null;',
            '        a, call(msgs));',
            '        yield call(msgs);',
            '        assert call(msgs);',
            '        agent.call(msgs);',
            '        var res = call(msgs);',
        ]:
            with self.subTest(line=line):
                self.assertFalse(is_declaration(line, 'call'))


class ModelProviderTest(unittest.TestCase):
    def test_only_distinct_production_entries_count(self):
        with tempfile.TemporaryDirectory() as directory:
            ext = Path(directory)
            modules = ext / 'agentscope-extensions-model'
            for source, contents in [
                ('first/src/main', '# comment\nexample.ModelA # provider\n'),
                ('second/src/main', 'example.ModelB\n\nexample.ModelA\n'),
                ('second/src/test', 'example.TestModel\n'),
            ]:
                services = modules / source / 'resources/META-INF/services'
                services.mkdir(parents=True)
                (services / 'io.agentscope.core.model.spi.ModelProvider').write_text(contents)
            self.assertEqual({'example.ModelA', 'example.ModelB'}, model_providers(ext))


if __name__ == '__main__':
    unittest.main()
