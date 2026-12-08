import base64
import io
import random
import re
from unittest.mock import patch

import pytest
from PIL import Image

import markdown_image_embedder as embedder


SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect width="4" height="4" fill="red"/></svg>'


def raster_bytes(image_format: str, large: bool = False) -> bytes:
    if large:
        pixels = random.Random(42).randbytes(64 * 64 * 3)
        image = Image.frombytes('RGB', (64, 64), pixels)
    else:
        image = Image.new('RGB', (4, 4), 'red')
    output = io.BytesIO()
    image.save(output, format=image_format)
    return output.getvalue()


def embed_image(data: bytes, url: str, path: str, max_width: int | None = None) -> tuple[str, dict]:
    markdown = f'![photo](<{url}>)'
    options = embedder.CommandLineOptions(quality_scale=9, max_width=max_width)
    with patch.object(embedder, 'download_image', return_value=data):
        if path == 'document':
            return embedder.process_markdown(markdown, options)
        match = embedder.find_image_links(markdown)[0]
        stats = {'total_image_size': 0, 'total_compressed_size': 0, 'non_embedded_resources': set()}
        return embedder.process_image_match(match, options, stats), stats


def embedded_payload(markdown: str) -> tuple[str, bytes]:
    matches = re.findall(r'data:([^;]+);base64,([A-Za-z0-9+/=]+)', markdown)
    assert len(matches) == 1
    mime_type, encoded = matches[0]
    return mime_type, base64.b64decode(encoded, validate=True)


@pytest.mark.parametrize('path', ['document', 'single_match'])
@pytest.mark.parametrize('image_format', ['PNG', 'WEBP', 'GIF', 'BMP', 'JPEG'])
def test_converted_images_are_labeled_jpeg(image_format: str, path: str) -> None:
    data = raster_bytes(image_format, large=True)
    assert len(data) > 1024
    output, stats = embed_image(data, f'https://example.test/image.{image_format.lower()}', path)
    mime_type, payload = embedded_payload(output)
    assert mime_type == 'image/jpeg'
    with Image.open(io.BytesIO(payload)) as image:
        assert image.format == 'JPEG'
        image.load()
    assert stats['non_embedded_resources'] == set()


@pytest.mark.parametrize('path', ['document', 'single_match'])
@pytest.mark.parametrize('image_format', ['PNG', 'WEBP', 'GIF', 'BMP', 'JPEG'])
@pytest.mark.parametrize('url', ['https://example.test/image.jpg', 'https://example.test/image?token=abc'])
def test_small_images_keep_their_actual_format_regardless_of_url(image_format: str, url: str, path: str) -> None:
    data = raster_bytes(image_format)
    assert len(data) <= 1024
    output, stats = embed_image(data, url, path)
    mime_type, payload = embedded_payload(output)
    assert payload == data
    with Image.open(io.BytesIO(payload)) as image:
        assert mime_type == Image.MIME[image.format]
    assert stats['non_embedded_resources'] == set()


@pytest.mark.parametrize('path', ['document', 'single_match'])
@pytest.mark.parametrize('data', [SVG, b'<svg width="4" height="4"/>'])
def test_small_svg_keeps_its_bytes_and_svg_label_without_rasterizer(data: bytes, path: str) -> None:
    with patch.object(embedder, 'SVG_SUPPORT', False):
        output, stats = embed_image(data, 'https://example.test/image?format=svg', path)
    mime_type, payload = embedded_payload(output)
    assert mime_type == 'image/svg+xml'
    assert payload == data
    assert stats['non_embedded_resources'] == set()


@pytest.mark.parametrize('path', ['document', 'single_match'])
def test_converted_svg_is_labeled_jpeg(path: str) -> None:
    # Mock only the optional SVG renderer; the JPEG encoder and label check are real.
    data = SVG.replace(b'</svg>', b'<!--' + b'padding ' * 160 + b'--></svg>')
    assert len(data) > 1024
    with patch.object(embedder, 'SVG_SUPPORT', True), \
            patch.object(embedder, 'svg2rlg', create=True, return_value=object()), \
            patch.object(embedder, 'renderPM', create=True) as renderer:
        renderer.drawToString.return_value = raster_bytes('PNG')
        output, stats = embed_image(data, 'https://example.test/image.svg', path)
    mime_type, payload = embedded_payload(output)
    assert mime_type == 'image/jpeg'
    with Image.open(io.BytesIO(payload)) as image:
        assert image.format == 'JPEG'
        image.load()
    assert stats['non_embedded_resources'] == set()


@pytest.mark.parametrize('path', ['document', 'single_match'])
@pytest.mark.parametrize('image_format', ['PNG', 'WEBP', 'GIF', 'JPEG'])
def test_resizing_small_images_labels_the_jpeg_result(image_format: str, path: str) -> None:
    data = raster_bytes(image_format)
    assert len(data) <= 1024
    output, _ = embed_image(data, f'https://example.test/image.{image_format.lower()}', path, max_width=2)
    mime_type, payload = embedded_payload(output)
    assert mime_type == 'image/jpeg'
    with Image.open(io.BytesIO(payload)) as image:
        assert image.format == 'JPEG'
        assert image.size == (2, 2)


@pytest.mark.parametrize('path', ['document', 'single_match'])
@pytest.mark.parametrize('data', [
    b'<html><body>Access denied</body></html>',
    b'<svg><broken>',
    b'<svg xmlns="https://example.test/not-svg"/>',
    b'\x89PNG\r\n\x1a\n',
])
def test_unrecognized_content_is_not_embedded_with_a_guessed_label(data: bytes, path: str) -> None:
    url = 'https://example.test/image.svg'
    output, stats = embed_image(data, url, path)
    assert output == f'![photo](<{url}>)'
    assert stats['non_embedded_resources'] == {url}
    assert stats['total_image_size'] == 0
    assert stats['total_compressed_size'] == 0
