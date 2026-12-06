"""Write comic pages to a PDF without keeping the whole book in memory."""

from io import BytesIO
from pathlib import Path

from PIL import Image


def write_image_pdf(image_paths, destination, dpi=100):
    if not image_paths:
        raise ValueError('No comic pages to convert')
    count = len(image_paths)
    offsets = [0] * (3 + 3 * count)
    with Path(destination).open('wb') as output:
        output.write(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')

        def object_at(number, body, stream=None):
            offsets[number] = output.tell()
            output.write(f'{number} 0 obj\n'.encode('ascii'))
            output.write(body.encode('ascii'))
            if stream is not None:
                output.write(b'\nstream\n')
                output.write(stream)
                output.write(b'\nendstream')
            output.write(b'\nendobj\n')

        object_at(1, '<< /Type /Catalog /Pages 2 0 R >>')
        kids = ' '.join(f'{3 + index * 3} 0 R' for index in range(count))
        object_at(2, f'<< /Type /Pages /Count {count} /Kids [ {kids} ] >>')

        for index, path in enumerate(image_paths):
            with Image.open(path) as source:
                width, height = source.size
                source.load()  # Reject damaged/truncated image data.
                if source.format == 'JPEG' and source.mode == 'RGB':
                    jpeg = Path(path).read_bytes()  # Preserve original JPEG quality.
                else:
                    with source.convert('RGB') as rgb, BytesIO() as buffer:
                        rgb.save(buffer, 'JPEG', quality=95)
                        jpeg = buffer.getvalue()
            page_width, page_height = width * 72 / dpi, height * 72 / dpi
            page = 3 + index * 3
            image, content = page + 1, page + 2
            commands = f'q\n{page_width:.6f} 0 0 {page_height:.6f} 0 0 cm\n/Im0 Do\nQ\n'.encode('ascii')
            object_at(page, f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_width:.6f} {page_height:.6f}] '
                      f'/Resources << /XObject << /Im0 {image} 0 R >> >> /Contents {content} 0 R >>')
            object_at(image, f'<< /Type /XObject /Subtype /Image /Width {width} /Height {height} '
                      f'/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpeg)} >>', jpeg)
            object_at(content, f'<< /Length {len(commands)} >>', commands)
            del jpeg

        xref = output.tell()
        output.write(f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode('ascii'))
        for offset in offsets[1:]:
            output.write(f'{offset:010d} 00000 n \n'.encode('ascii'))
        output.write(f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode('ascii'))
