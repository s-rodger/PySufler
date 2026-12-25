import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon, QImage
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication
from pysufler import app_info
from pysufler.windows_brand import set_app_id, get_app_id

ROOT=Path(__file__).resolve().parent
SIZES={16,24,32,48,64,128,256}


class BrandingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def test_svg_is_local_vector(self):
        path=ROOT/'assets/brand/pysufler-mark.svg'
        self.assertTrue(QSvgRenderer(str(path)).isValid())
        text=path.read_text(encoding='utf-8')
        for forbidden in ('<script','<image','foreignObject','href='):self.assertNotIn(forbidden,text)

    def test_ico_contains_all_rgba_png_sizes(self):
        data=(ROOT/'meeting_helper.ico').read_bytes()
        self.assertEqual(struct.unpack_from('<HHH',data),(0,1,7))
        sizes=set()
        for i in range(7):
            w,h,_,_,planes,bits,length,offset=struct.unpack_from('<BBBBHHII',data,6+16*i)
            sizes.add(w or 256);self.assertEqual(w,h);self.assertEqual((planes,bits),(1,32))
            self.assertLessEqual(offset+length,len(data));self.assertEqual(data[offset:offset+8],b'\x89PNG\r\n\x1a\n')
        self.assertEqual(sizes,SIZES)

    def test_qicon_and_small_png_have_visible_two_color_mark(self):
        icon=QIcon(str(ROOT/'meeting_helper.ico'))
        self.assertEqual({s.width() for s in icon.availableSizes()},SIZES)
        for size in SIZES:
            image=QImage(str(ROOT/f'assets/brand/pysufler-{size}.png'))
            self.assertEqual(image.size(),QSize(size,size));self.assertEqual(image.pixelColor(0,0).alpha(),0)
            colors=[image.pixelColor(x,y) for x in range(size) for y in range(size)]
            self.assertTrue(any(c.green()>130 and c.blue()>130 and c.red()<140 and c.alpha()>200 for c in colors))
            self.assertTrue(any(c.red()>140 and c.blue()>160 and c.alpha()>200 for c in colors))
            self.assertFalse(icon.pixmap(size,size).isNull())

    def test_build_metadata_allowlist(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'build-info.json').write_text(json.dumps({'version':'2.0.0.23 preview','commit':'abc123','built_at':'2026-01-01T00:00:00Z','api_key':'never expose'}),encoding='utf-8')
            with patch.object(app_info,'ROOT',root):
                app_info.build_info.cache_clear()
                result=app_info.build_info()
                self.assertEqual(set(result),{'version','commit','built_at'})
                self.assertNotIn('never expose',json.dumps(result))
        app_info.build_info.cache_clear()

    def test_explicit_windows_identity(self):
        old=get_app_id()
        try:
            self.assertTrue(set_app_id(app_info.APP_ID))
            self.assertEqual(get_app_id(),app_info.APP_ID)
        finally:
            if old:set_app_id(old)


if __name__=='__main__':unittest.main()
