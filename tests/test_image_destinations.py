import base64
import io
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest
from PIL import Image

import markdown_image_embedder as embedder


@pytest.mark.parametrize(
    ('destination', 'expected'),
    [
        ('<https://example.test/image.webp>', 'https://example.test/image.webp'),
        ('https://example.test/image.webp', 'https://example.test/image.webp'),
        ('<https://example.test/a (b).png>', 'https://example.test/a (b).png'),
        ('https://example.test/a(b(c)).png', 'https://example.test/a(b(c)).png'),
        (r'https://example.test/a\(b\).png', 'https://example.test/a(b).png'),
        ('<https://example.test/image.png?a=1&amp;b=2>', 'https://example.test/image.png?a=1&b=2'),
        ('<https://example.test/image.png?literal=&amp;copy;>', 'https://example.test/image.png?literal=&copy;'),
        (r'<https://example.test/image.png?literal=\&amp;>', 'https://example.test/image.png?literal=&amp;'),
        ('<https://example.test/image.png?a=1&notit;=2>', 'https://example.test/image.png?a=1&notit;=2'),
        ('<https://example.test/image.png?a=1&copy=2>', 'https://example.test/image.png?a=1&copy=2'),
        ('<https://example.test/image.png?a=1&#38;b=2>', 'https://example.test/image.png?a=1&b=2'),
        ('<https://example.test/image.png?a=1&#x26;b=2>', 'https://example.test/image.png?a=1&b=2'),
        ('<images/my image.png>', 'images/my image.png'),
        (r'<C:\images\my image.png>', r'C:\images\my image.png'),
        ('<https://example.test/a%20b.png?x=%26>', 'https://example.test/a%20b.png?x=%26'),
    ],
)
@pytest.mark.parametrize('style', ['inline', 'reference'])
def test_markdown_destination_syntax(destination: str, expected: str, style: str) -> None:
    if style == 'inline':
        markdown = f'Before ![image]({destination}) after'
    else:
        markdown = f'Before ![image][ref] after\n\n[ref]: {destination}\n'
    matches = embedder.find_image_links(markdown)
    assert len(matches) == 1
    assert matches[0].url == expected
    assert markdown[matches[0].position:matches[0].position + matches[0].length] == matches[0].original_text
    assert matches[0].original_text.endswith(')' if style == 'inline' else ']')


@pytest.mark.parametrize('title', ['"Image title"', "'Image title'", '(Image title)'])
@pytest.mark.parametrize('destination', ['<https://example.test/a(b).jpg>', 'https://example.test/a(b).jpg'])
def test_inline_title_is_not_part_of_download_url(destination: str, title: str) -> None:
    markdown = f'![photo]({destination} {title})'
    matches = embedder.find_image_links(markdown)
    assert len(matches) == 1
    assert matches[0].url == 'https://example.test/a(b).jpg'
    assert matches[0].original_text == markdown


@pytest.mark.parametrize('destination', ['<data:image/png;base64,YQ==>', 'data:image/png;base64,YQ=='])
def test_already_embedded_images_are_preserved(destination: str) -> None:
    markdown = f'![inline]({destination})\n![ref][r]\n\n[r]: {destination}\n'
    assert embedder.find_image_links(markdown) == []
    output, stats = embedder.process_markdown(markdown, embedder.CommandLineOptions())
    assert output == markdown
    assert stats['images_processed'] == 0


@pytest.mark.parametrize('markdown', [
    '![bad](<https://example.test/no-close.png)',
    '![bad](<https://example.test/nested<bad>.png>)',
    '![bad](<https://example.test/line\nbreak.png>)',
    '![bad](https://example.test/unbalanced(a.png)',
    '![bad](https://example.test/a.png "unfinished title)',
])
def test_malformed_destinations_are_not_partially_replaced(markdown: str) -> None:
    assert embedder.find_image_links(markdown) == []


def test_linked_reference_images_do_not_capture_the_surrounding_article_link() -> None:
    markdown = '[![][photo] **Article**](https://example.test/article)\n\n[photo]: <https://example.test/photo.webp> "Photo"\n'
    matches = embedder.find_image_links(markdown)
    assert len(matches) == 1
    assert matches[0].url == 'https://example.test/photo.webp'
    assert matches[0].original_text == '![][photo]'


def test_obsidian_destinations_keep_their_existing_semantics() -> None:
    markdown = r'![[C:\images\photo.png|320x240]] ![[./_resources/a&amp;b.png]]'
    matches = embedder.find_image_links(markdown)
    assert [match.url for match in matches] == [r'C:\images\photo.png|320x240', './_resources/a&amp;b.png']


def test_reference_title_and_indentation() -> None:
    matches = embedder.find_image_links('![photo][id]\n\n  [id]: <images/my image.png> "Photo title"\n')
    assert len(matches) == 1
    assert matches[0].url == 'images/my image.png'


def test_reference_destination_on_following_line() -> None:
    matches = embedder.find_image_links('![photo][id]\n\n[id]:\n  <https://example.test/photo.jpg>\n')
    assert len(matches) == 1
    assert matches[0].url == 'https://example.test/photo.jpg'


def png_bytes() -> bytes:
    output = io.BytesIO()
    Image.new('RGB', (4, 4), 'red').save(output, format='PNG')
    return output.getvalue()


def test_remote_reference_is_downloaded_and_embedded_once_for_repeated_placements() -> None:
    markdown = '![One][photo]\n[![Two][photo]](https://example.test/article)\n\n[photo]: <https://example.test/photo.png?a=1&amp;b=2>\n'
    data = png_bytes()
    with patch.object(embedder, 'download_image', return_value=data) as download:
        output, stats = embedder.process_markdown(markdown, embedder.CommandLineOptions(quality_scale=9))
    download.assert_called_once_with('https://example.test/photo.png?a=1&b=2')
    assert stats['images_processed'] == 1
    assert stats['non_embedded_resources'] == set()
    assert output.count('][mie-img-1]') == 2
    assert f'data:image/png;base64,{base64.b64encode(data).decode("ascii")}' in output
    assert '[![Two][mie-img-1]](https://example.test/article)' in output


def test_techspot_export_routes_all_25_image_placements_to_24_downloads() -> None:
    fixture = Path(__file__).parent / 'fixtures' / 'techspot-images.md'
    markdown = fixture.read_text(encoding='utf-8')
    matches = embedder.find_image_links(markdown)
    assert len(matches) == 25
    assert len({match.url for match in matches}) == 24
    assert all(match.url.startswith('https://www.techspot.com/') for match in matches)
    with patch.object(embedder, 'download_image', return_value=png_bytes()) as download:
        output, stats = embedder.process_markdown(markdown, embedder.CommandLineOptions(quality_scale=9))
    assert download.call_count == 24
    assert stats['images_processed'] == 24
    assert stats['non_embedded_resources'] == set()
    assert output.count('][mie-img-') == 25
    assert embedder.find_image_links(output) == []


def test_failed_download_keeps_original_markdown_and_reports_decoded_url() -> None:
    markdown = '![photo][id]\n\n[id]: <https://example.test/photo.png>\n'
    with patch.object(embedder, 'download_image', return_value=None) as download:
        output, stats = embedder.process_markdown(markdown, embedder.CommandLineOptions())
    download.assert_called_once_with('https://example.test/photo.png')
    assert output == markdown
    assert stats['non_embedded_resources'] == {'https://example.test/photo.png'}


@pytest.mark.parametrize('pipe', [r'\|', '&#124;', '|'])
def test_markdown_query_pipes_are_not_treated_as_obsidian_dimensions(pipe: str) -> None:
    markdown = f'![photo](<https://example.test/photo.png?options=a{pipe}b>)'
    with patch.object(embedder, 'download_image', return_value=png_bytes()) as download:
        _, stats = embedder.process_markdown(markdown, embedder.CommandLineOptions())
    download.assert_called_once_with('https://example.test/photo.png?options=a|b')
    assert stats['images_processed'] == 1


def test_cli_backup_and_local_angle_destination(tmp_path: Path) -> None:
    image = tmp_path / 'my image.png'
    image.write_bytes(png_bytes())
    markdown = tmp_path / 'input.md'
    original = '![photo][id]\n\n[id]: <my image.png>\n'
    markdown.write_text(original, encoding='utf-8')
    command = [sys.executable, '-B', str(Path(embedder.__file__)), '-q', '9', '-b', '-v', str(markdown)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert 'Images Found=1' in result.stderr
    assert 'data:image/png;base64,' in markdown.read_text(encoding='utf-8')
    assert markdown.with_suffix('.md.bak').read_text(encoding='utf-8') == original
