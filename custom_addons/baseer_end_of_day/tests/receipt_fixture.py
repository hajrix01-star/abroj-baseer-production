import base64
import io
from functools import lru_cache

from PIL import Image


@lru_cache(maxsize=1)
def _receipt_image():
    with Image.new('RGB', (32, 24), 'white') as image, io.BytesIO() as stream:
        image.save(stream, format='PNG')
        return base64.b64encode(stream.getvalue()).decode('ascii')


def receipt_uploads():
    return [{'image': _receipt_image()}]
