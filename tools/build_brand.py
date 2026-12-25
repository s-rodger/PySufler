"""Deterministic SVG -> PNG / multires ICO, using existing Qt only."""
import struct
from pathlib import Path
from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QColor
from PySide6.QtSvg import QSvgRenderer

ROOT=Path(__file__).resolve().parents[1]
BRAND=ROOT/'assets'/'brand'
SIZES=(16,24,32,48,64,128,256)


def build():
    renderer=QSvgRenderer(str(BRAND/'pysufler-mark.svg'))
    if not renderer.isValid():raise ValueError('Invalid SVG')
    images=[];chunks=[]
    for size in (*SIZES,512):
        large=QImage(size*4,size*4,QImage.Format_ARGB32_Premultiplied);large.fill(Qt.transparent)
        painter=QPainter(large);painter.setRenderHint(QPainter.Antialiasing);renderer.render(painter);painter.end()
        image=large.scaled(size,size,Qt.KeepAspectRatio,Qt.SmoothTransformation)
        image.save(str(BRAND/f'pysufler-{size}.png'))
        if size in SIZES:
            data=QByteArray();buffer=QBuffer(data);buffer.open(QIODevice.WriteOnly);image.save(buffer,'PNG');buffer.close()
            chunks.append(bytes(data));images.append(image)
    offset=6+16*len(SIZES);directory=[]
    for size,data in zip(SIZES,chunks):
        directory.append(struct.pack('<BBBBHHII',size if size<256 else 0,size if size<256 else 0,0,0,1,32,len(data),offset));offset+=len(data)
    (ROOT/'meeting_helper.ico').write_bytes(struct.pack('<HHH',0,1,len(SIZES))+b''.join(directory)+b''.join(chunks))
    # Review sheet is rendered directly from the exported icons, never a mock taskbar.
    sheet=QImage(800,584,QImage.Format_ARGB32);sheet.fill(QColor('#17181c'));p=QPainter(sheet)
    p.fillRect(QRectF(0,292,800,292),QColor('#f4f5f8'))
    x=16
    for image,size in zip(images,SIZES):
        p.drawImage(x,16,image)
        p.drawImage(x,308,image)
        x+=size+25
    p.end();sheet.save(str(BRAND/'sizes-review.png'))
    print('BRAND_SIZES',SIZES)


if __name__=='__main__':build()
