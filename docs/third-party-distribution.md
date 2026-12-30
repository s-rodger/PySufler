# PySufler 2.6.1 distribution notices

The PySufler application code is MIT. The license text is supplied in this directory.

The Windows builds dynamically load Qt 6.11.1, PySide6 and Shiboken. The Qt components used by the desktop are distributed under their open-source terms, including LGPL-3.0. Qt WebEngine and Chromium include third-party components under their respective terms. Qt WebEngine's Chromium notices are available at `chrome://credits` when opened in a Qt WebEngine page.

- [Qt source archives](https://download.qt.io/official_releases/qt/6.11/6.11.1/)
- [Qt for Python sources](https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.11.1)
- [Qt WebEngine and Chromium notices](https://doc.qt.io/qtwebengine/qtwebengine-licensing.html)
- [Qt for Python licenses](https://doc.qt.io/qtforpython-6/licenses.html)

The dynamic libraries in the portable distribution are separate files. Their licenses continue to apply when changing or replacing these files for debugging library modifications. See the accompanying dependency license files and upstream notices.

The distribution does not include TinyASR executables or weights, Sherpa or Nemotron weights, server TTS engines or model weights, or private speech samples. Any additional component obtained separately retains its own terms.
