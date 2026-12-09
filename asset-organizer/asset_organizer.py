# -*- coding: utf-8 -*-
"""에셋 정리기 v2.0  (PySide6 · 다크 글래스 UI)

상위 폴더 아래의 에셋 폴더들을 훑어보며 이미지를 고르고,
고른 이미지를 한 폴더로 복사하면서 파일 이름을 번호만 남도록 정리한다.
"""
import os
import re
import sys
import json
import time
import shutil
import logging
import tempfile
import threading
import traceback
import subprocess
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from PIL import Image, ImageOps, ImageFilter, ImageEnhance

from PySide6.QtCore import (Qt, QObject, Signal, QSize, QRectF, QPointF, QTimer, QModelIndex,
                            QAbstractListModel, QPropertyAnimation, QEasingCurve, Property, QPoint)
from PySide6.QtGui import (QPainter, QColor, QLinearGradient, QRadialGradient, QPainterPath, QPen, QBrush,
                           QImage, QPixmap, QFont, QIcon, QKeySequence, QShortcut, QFontMetrics)
from PySide6.QtWidgets import (QApplication, QWidget, QMainWindow, QFrame, QLabel, QPushButton, QLineEdit,
                               QComboBox, QSpinBox, QListView, QListWidget, QListWidgetItem, QStyledItemDelegate,
                               QStyle, QSplitter, QVBoxLayout, QHBoxLayout, QGridLayout, QAbstractButton,
                               QAbstractItemView, QFileDialog, QMessageBox, QDialog, QTreeWidget, QTreeWidgetItem,
                               QProgressBar, QMenu, QGraphicsOpacityEffect, QSizePolicy, QHeaderView, QButtonGroup)

APP_NAME = "에셋 정리기"
VERSION = "2.0"
IMG_EXTS = {'.png', '.jpg', '.jpeg', '.bmp', '.webp', '.gif', '.tga', '.tif', '.tiff'}
BACKUP_DIRNAME = ".에셋정리기_백업"

RULE_MODES = [
    ('file_lead', "파일명 맨 앞 숫자"),
    ('file_any', "파일명 첫 번째 숫자"),
    ('folder', "폴더명 숫자"),
    ('seq', "일련번호 (1, 2, 3 …)"),
]
PAD_MODES = [('keep', "원래 자릿수 유지"), ('strip', "앞의 0 제거"), ('pad', "자릿수 맞추기")]
NONUM_MODES = [('exclude', "복사에서 제외"), ('keep', "원래 이름 유지")]
POLICIES = [
    ('stop', "충돌 시 멈춤 (직접 해결)"),
    ('skip', "충돌 파일 건너뛰기"),
    ('suffix', "뒤에 _1, _2 붙이기"),
    ('overwrite', "덮어쓰기 (기존 파일 백업)"),
]
SORTS = ["이름순 (숫자)", "이름 역순", "수정일 (최신순)", "수정일 (오래된순)", "파일 크기 (큰 순)"]
THUMB_SIZES = {'S': 96, 'M': 136, 'L': 196}


# ================================================================ 공통 유틸
def natural_key(s):
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r'(\d+)', s)]


def app_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def settings_dir():
    override = os.environ.get('ASSET_ORG_SETTINGS_DIR')
    if override:
        os.makedirs(override, exist_ok=True)
        return override
    d = app_dir()
    try:
        probe = os.path.join(d, '.write_test')
        with open(probe, 'w') as f:
            f.write('x')
        os.remove(probe)
        return d
    except OSError:
        d = os.path.join(os.environ.get('LOCALAPPDATA', os.path.expanduser('~')), APP_NAME)
        os.makedirs(d, exist_ok=True)
        return d


def human_size(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f"{n:.0f} {unit}" if unit == 'B' else f"{n:.1f} {unit}"
        n /= 1024


def same_path(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def is_inside(child, parent):
    try:
        c = os.path.normcase(os.path.abspath(child))
        p = os.path.normcase(os.path.abspath(parent))
        return c == p or c.startswith(p.rstrip('\\/') + os.sep)
    except Exception:
        return False


# ================================================================ 데이터 / 스캔
class Asset:
    __slots__ = ('path', 'name', 'folder', 'size', 'mtime')

    def __init__(self, path, name, folder, size, mtime):
        self.path, self.name, self.folder, self.size, self.mtime = path, name, folder, size, mtime


class Folder:
    __slots__ = ('idx', 'path', 'rel', 'display', 'assets', 'nkey')

    def __init__(self, idx, path, rel):
        self.idx, self.path, self.rel, self.assets = idx, path, rel, []
        self.display = "(상위 폴더 자체)" if rel == '.' else rel.replace('\\', '/')
        self.nkey = natural_key(self.display)


def scan_tree(root, exclude=None):
    """이미지가 들어 있는 폴더 목록을 만든다. 파일 크기·수정 시각은 여기서 한 번만 읽는다."""
    found = []
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs
                   if d != BACKUP_DIRNAME and not (exclude and is_inside(os.path.join(cur, d), exclude))]
        assets = []
        for f in files:
            if os.path.splitext(f)[1].lower() not in IMG_EXTS or f.startswith('.tmp_'):
                continue
            p = os.path.join(cur, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            assets.append((p, f, st.st_size, st.st_mtime))
        if assets:
            found.append((cur, os.path.relpath(cur, root), assets))
    found.sort(key=lambda t: natural_key(t[1].replace('\\', '/')))
    folders = []
    for i, (cur, rel, assets) in enumerate(found):
        fo = Folder(i, cur, rel)
        fo.assets = sorted((Asset(p, n, fo, s, m) for p, n, s, m in assets), key=lambda a: natural_key(a.name))
        folders.append(fo)
    return folders


# ================================================================ 이름 규칙 / 복사 계획
class Rules:
    def __init__(self, mode='file_lead', pad='keep', padn=3, start=1, nonum='exclude'):
        self.mode, self.pad, self.padn, self.start, self.nonum = mode, pad, padn, start, nonum

    def fmt(self, digits):
        if self.pad == 'keep':
            return digits
        n = str(int(digits))
        return n if self.pad == 'strip' else n.zfill(self.padn)

    def number_for(self, a):
        """선택 여부와 상관없이 정해지는 번호. 일련번호 모드는 None."""
        stem = os.path.splitext(a.name)[0]
        if self.mode == 'file_lead':
            m = re.match(r'\d+', stem)
        elif self.mode == 'file_any':
            m = re.search(r'\d+', stem)
        elif self.mode == 'folder':
            m = re.search(r'\d+', os.path.basename(a.folder.path))
        else:
            return None
        return self.fmt(m.group()) if m else None

    def target_name(self, a, num):
        stem, ext = os.path.splitext(a.name)
        if num is None:
            return stem + ext if (self.nonum == 'keep' and self.mode != 'seq') else None
        return num + ext

    def seq_numbers(self, assets):
        return {a.path: self.fmt(str(self.start + i)) for i, a in enumerate(assets)}


def build_plan(assets, dest, rules, policy, excluded, check_dest=True):
    """assets: 정렬된 선택 목록. 각 항목의 저장 이름과 동작(copy/overwrite/skip/blocked/excluded)을 정한다."""
    included = [a for a in assets if a.path not in excluded]
    seq = rules.seq_numbers(included) if rules.mode == 'seq' else None
    existing = set()
    if check_dest and os.path.isdir(dest):
        try:
            existing = {n.casefold() for n in os.listdir(dest)}
        except OSError:
            pass
    taken, items = set(), []

    def free(base, ext):
        k = 1
        while True:
            n = f"{base}_{k}{ext}"
            if n.casefold() not in taken and n.casefold() not in existing:
                return n
            k += 1

    for a in assets:
        it = {'asset': a, 'name': None, 'action': 'copy', 'note': ''}
        items.append(it)
        if a.path in excluded:
            it['action'], it['note'] = 'excluded', "직접 제외함"
            continue
        num = seq[a.path] if seq is not None else rules.number_for(a)
        name = rules.target_name(a, num)
        if name is None:
            it['action'], it['note'] = 'skip', "번호 없음"
            continue
        if num is None:
            it['note'] = "번호 없음 → 원래 이름"
        if same_path(os.path.join(dest, name), a.path):
            it['name'], it['action'], it['note'] = name, 'skip', "원본과 같은 위치"
            continue
        key = name.casefold()
        dup, exist = key in taken, key in existing
        if dup or exist:
            why = "선택한 파일끼리 이름이 같음" if dup else "저장 폴더에 이미 있음"
            base, ext = os.path.splitext(name)
            if policy == 'stop':
                it['action'], it['note'] = 'blocked', why
            elif policy == 'skip':
                it['action'], it['note'] = 'skip', why
            elif policy == 'suffix' or (policy == 'overwrite' and dup):
                name = free(base, ext)
                it['note'] = f"{why} → 접미사"
            else:
                it['action'], it['note'] = 'overwrite', f"{why} → 백업 후 덮어씀"
        it['name'] = name
        if it['action'] in ('copy', 'overwrite', 'blocked'):
            taken.add(name.casefold())
    return items


def run_batch(items, dest, progress=None):
    """임시 파일로 복사한 뒤 최종 이름으로 바꾼다. 결과와 되돌리기 기록을 돌려준다."""
    os.makedirs(dest, exist_ok=True)
    todo = [it for it in items if it['action'] in ('copy', 'overwrite')]
    record, errors = [], []
    ok = skip = fail = 0
    backup_root = None
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    for n, it in enumerate(todo, 1):
        a = it['asset']
        target = os.path.join(dest, it['name'])
        tmp = os.path.join(dest, f".tmp_{os.getpid()}_{n}{os.path.splitext(a.name)[1]}")
        backup = None
        try:
            if not os.path.exists(a.path):
                raise FileNotFoundError("원본 파일이 사라졌습니다")
            if it['action'] == 'copy' and os.path.exists(target):
                skip += 1
                errors.append((a.name, it['name'], "확인 뒤에 같은 이름 파일이 생겨 건너뜀"))
                continue
            if it['action'] == 'overwrite' and os.path.exists(target):
                if backup_root is None:
                    backup_root = os.path.join(dest, BACKUP_DIRNAME, stamp)
                    os.makedirs(backup_root, exist_ok=True)
                    try:
                        import ctypes
                        ctypes.windll.kernel32.SetFileAttributesW(os.path.join(dest, BACKUP_DIRNAME), 2)
                    except Exception:
                        pass
                backup = os.path.join(backup_root, it['name'])
                shutil.move(target, backup)
            shutil.copy2(a.path, tmp)
            os.replace(tmp, target)
            st = os.stat(target)
            record.append({'path': target, 'size': st.st_size, 'mtime': st.st_mtime, 'backup': backup,
                           'src': a.path})
            ok += 1
        except Exception as e:
            fail += 1
            errors.append((a.name, it['name'], str(e)))
            logging.exception("복사 실패: %s", a.path)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
                if backup and os.path.exists(backup) and not os.path.exists(target):
                    shutil.move(backup, target)
            except Exception:
                pass
        finally:
            if progress:
                progress(n, len(todo), it['name'])
    return {'ok': ok, 'skip': skip, 'fail': fail, 'errors': errors, 'record': record, 'dest': dest}


def undo_batch(rec):
    removed = kept = restored = 0
    for it in reversed(rec.get('items', [])):
        p = it['path']
        try:
            if os.path.exists(p):
                st = os.stat(p)
                if st.st_size == it['size'] and abs(st.st_mtime - it['mtime']) < 2:
                    os.remove(p)
                    removed += 1
                else:
                    kept += 1
                    continue
            b = it.get('backup')
            if b and os.path.exists(b) and not os.path.exists(p):
                shutil.move(b, p)
                restored += 1
        except Exception:
            kept += 1
            logging.exception("되돌리기 실패: %s", p)
    return removed, restored, kept


# ================================================================ 이미지 로딩
def load_rgba(path, box):
    with Image.open(path) as src:
        orig = src.size
        if src.format == 'JPEG':
            src.draft('RGB', box)
        im = src
        try:
            im = ImageOps.exif_transpose(src)
        except Exception:
            pass
        im = im.convert('RGBA')   # 새 이미지가 만들어지므로 src를 닫아도 안전하다
    im.thumbnail(box, Image.LANCZOS)
    return im, orig


def to_qimage(im):
    im = im.convert('RGBA')
    data = im.tobytes('raw', 'RGBA')
    return QImage(data, im.width, im.height, im.width * 4, QImage.Format.Format_RGBA8888).copy()


# ================================================================ 디자인 토큰
COL = {
    'text': QColor(242, 244, 250), 'sub': QColor(235, 238, 245, 160), 'dim': QColor(235, 238, 245, 100),
    'accent': QColor(10, 132, 255), 'accent2': QColor(94, 92, 230), 'green': QColor(48, 209, 88),
    'yellow': QColor(255, 214, 10), 'red': QColor(255, 69, 58), 'base0': QColor('#0b1122'),
    'base1': QColor('#160f26'),
}
BLOBS = [  # (x, y, 반지름, 색, 알파) — 배경에 번지는 빛
    (0.10, 0.05, 0.55, '#2f6bff', 120),
    (0.92, 0.18, 0.50, '#9b4dff', 95),
    (0.62, 1.00, 0.55, '#00b8c4', 70),
    (0.00, 0.95, 0.40, '#ff4f8b', 55),
    (0.50, 0.45, 0.35, '#3a4cff', 35),
]
UI_FONTS = ["Segoe UI Variable Text", "Segoe UI", "Malgun Gothic"]
ICON_FONTS = ["Segoe Fluent Icons", "Segoe MDL2 Assets"]
IC = {'folder': '', 'save': '', 'refresh': '', 'undo': '', 'search': '',
      'open': '', 'next': '', 'check': '', 'clear': '', 'reveal': '',
      'select': ''}


def ui_font(pt=10, weight=None):
    f = QFont()
    f.setFamilies(UI_FONTS)
    f.setPointSizeF(pt)
    if weight:
        f.setWeight(weight)
    return f


def glyph_icon(key, px=16, color=None):
    color = color or COL['text']
    pm = QPixmap(px * 3, px * 3)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    f = QFont()
    f.setFamilies(ICON_FONTS)
    f.setPixelSize(int(px * 3 * 0.78))
    p.setFont(f)
    p.setPen(color)
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, IC.get(key, key))
    p.end()
    pm.setDevicePixelRatio(3)
    return QIcon(pm)


def blend(a, b, t):
    return QColor(int(a.red() + (b.red() - a.red()) * t), int(a.green() + (b.green() - a.green()) * t),
                  int(a.blue() + (b.blue() - a.blue()) * t), int(a.alpha() + (b.alpha() - a.alpha()) * t))


def make_arrow_images():
    """콤보박스·스핀박스 화살표 이미지를 만들어 둔다 (QSS는 파일 경로만 받는다)."""
    d = os.path.join(tempfile.gettempdir(), 'asset_organizer_ui')
    os.makedirs(d, exist_ok=True)
    out = {}
    for name, pts in (('down', [(3, 6), (8, 11), (13, 6)]), ('up', [(3, 10), (8, 5), (13, 10)])):
        pm = QPixmap(32, 32)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(235, 238, 245, 190), 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                   Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        path = QPainterPath(QPointF(pts[0][0] * 2, pts[0][1] * 2))
        for x, y in pts[1:]:
            path.lineTo(x * 2, y * 2)
        p.drawPath(path)
        p.end()
        fp = os.path.join(d, f'{name}.png')
        pm.save(fp)
        out[name] = fp.replace('\\', '/')
    return out


def build_qss(arrows):
    return f"""
* {{ color: #f2f4fa; }}
QMainWindow, QDialog {{ background: #0d1224; }}
QLabel#h1 {{ font-size: 16pt; font-weight: 600; }}
QLabel#h2 {{ font-size: 11.5pt; font-weight: 600; }}
QLabel#h3 {{ font-size: 10.5pt; font-weight: 600; }}
QLabel#sub {{ color: rgba(235,238,245,0.62); }}
QLabel#dim {{ color: rgba(235,238,245,0.42); font-size: 8.5pt; }}
QLabel#appTitle {{ font-size: 12.5pt; font-weight: 700; padding-right: 6px; }}
QLabel#path {{ color: rgba(235,238,245,0.80); }}
QLabel#pathEmpty {{ color: rgba(235,238,245,0.40); }}
QLabel#pill {{ background: rgba(10,132,255,0.22); border: 1px solid rgba(120,180,255,0.45);
              border-radius: 13px; padding: 4px 12px; font-weight: 600; color: #cfe3ff; }}
QLabel#pillWarn {{ background: rgba(255,214,10,0.16); border: 1px solid rgba(255,214,10,0.45);
              border-radius: 13px; padding: 4px 12px; font-weight: 600; color: #ffe680; }}
QLabel#pillMute {{ background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.12);
              border-radius: 13px; padding: 4px 12px; color: rgba(235,238,245,0.55); }}
QLabel#chip {{ background: rgba(255,214,10,0.14); border: 1px solid rgba(255,214,10,0.35);
              border-radius: 11px; padding: 2px 10px; color: #ffe27a; font-size: 9pt; }}
QLabel#status {{ font-size: 11pt; font-weight: 600; }}

QPushButton {{ background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.16);
              border-radius: 16px; padding: 6px 16px; min-height: 20px; }}
QPushButton:hover {{ background: rgba(255,255,255,0.15); border-color: rgba(255,255,255,0.26); }}
QPushButton:pressed {{ background: rgba(255,255,255,0.05); }}
QPushButton:disabled {{ color: rgba(235,238,245,0.30); background: rgba(255,255,255,0.03);
              border-color: rgba(255,255,255,0.06); }}
QPushButton#iconBtn {{ padding: 0px; min-width: 32px; max-width: 32px; min-height: 32px; max-height: 32px;
              border-radius: 16px; }}
QPushButton#accent {{ background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #48a3ff, stop:1 #0a7cff);
              border: 1px solid rgba(255,255,255,0.38); font-weight: 600; padding: 7px 22px; border-radius: 18px; }}
QPushButton#accent:hover {{ background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #62b1ff, stop:1 #2590ff); }}
QPushButton#accent:pressed {{ background: #0a6ce0; }}
QPushButton#accent:disabled {{ background: rgba(10,132,255,0.22); color: rgba(235,238,245,0.40);
              border-color: rgba(255,255,255,0.10); }}

QFrame#seg {{ background: rgba(255,255,255,0.07); border: 1px solid rgba(255,255,255,0.12); border-radius: 17px; }}
QPushButton#segbtn {{ background: transparent; border: none; border-radius: 14px; padding: 4px 14px;
              min-height: 20px; color: rgba(235,238,245,0.62); }}
QPushButton#segbtn:hover {{ color: #ffffff; background: rgba(255,255,255,0.06); }}
QPushButton#segbtn:checked {{ background: rgba(255,255,255,0.22); color: #ffffff; font-weight: 600; }}

QLineEdit {{ background: rgba(255,255,255,0.07); border: 1px solid rgba(255,255,255,0.13);
              border-radius: 16px; padding: 6px 10px; selection-background-color: #0a84ff; }}
QLineEdit:focus {{ border: 1px solid rgba(10,132,255,0.85); background: rgba(255,255,255,0.10); }}

QComboBox {{ background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.15);
              border-radius: 15px; padding: 5px 30px 5px 14px; min-height: 20px; }}
QComboBox:hover {{ background: rgba(255,255,255,0.13); }}
QComboBox:disabled {{ color: rgba(235,238,245,0.32); background: rgba(255,255,255,0.03); }}
QComboBox::drop-down {{ border: none; width: 28px; subcontrol-origin: padding; subcontrol-position: center right; }}
QComboBox::down-arrow {{ image: url("{arrows['down']}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: #1a2036; border: 1px solid rgba(255,255,255,0.14);
              border-radius: 12px; padding: 6px; outline: 0; selection-background-color: #0a84ff; }}
QComboBox QAbstractItemView::item {{ min-height: 28px; padding: 0 10px; border-radius: 8px; }}

QSpinBox {{ background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.15);
              border-radius: 15px; padding: 5px 4px 5px 12px; min-height: 20px; }}
QSpinBox:disabled {{ color: rgba(235,238,245,0.32); background: rgba(255,255,255,0.03); }}
QSpinBox::up-button, QSpinBox::down-button {{ border: none; width: 20px; background: transparent; }}
QSpinBox::up-button {{ subcontrol-position: top right; margin: 3px 6px 0 0; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; margin: 0 6px 3px 0; }}
QSpinBox::up-arrow {{ image: url("{arrows['up']}"); width: 10px; height: 10px; }}
QSpinBox::down-arrow {{ image: url("{arrows['down']}"); width: 10px; height: 10px; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 6px 2px 6px 0; }}
QScrollBar::handle:vertical {{ background: rgba(255,255,255,0.22); border-radius: 4px; min-height: 36px; }}
QScrollBar::handle:vertical:hover {{ background: rgba(255,255,255,0.38); }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QScrollBar:horizontal {{ height: 0; }}

QListView, QListWidget, QTreeWidget {{ background: transparent; border: none; outline: 0; }}
QTreeWidget::item {{ height: 30px; }}
QTreeWidget::item:selected {{ background: rgba(10,132,255,0.35); }}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{ background: transparent; color: rgba(235,238,245,0.60); border: none;
              border-bottom: 1px solid rgba(255,255,255,0.10); padding: 6px 8px; font-weight: 600; }}

QProgressBar {{ background: rgba(255,255,255,0.08); border: none; border-radius: 4px; max-height: 8px; }}
QProgressBar::chunk {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #0a84ff, stop:1 #5e5ce6);
              border-radius: 4px; }}

QSplitter::handle {{ background: transparent; }}
QToolTip {{ background: #1c2238; color: #f2f4fa; border: 1px solid rgba(255,255,255,0.15); padding: 5px 8px; }}
QMenu {{ background: rgba(28,33,54,0.97); border: 1px solid rgba(255,255,255,0.14); border-radius: 12px;
              padding: 6px; }}
QMenu::item {{ padding: 7px 22px 7px 14px; border-radius: 8px; }}
QMenu::item:selected {{ background: #0a84ff; }}
QMenu::separator {{ height: 1px; background: rgba(255,255,255,0.10); margin: 5px 8px; }}
QMessageBox {{ background: #141a2e; }}
QMessageBox QLabel {{ color: #f2f4fa; }}
QMessageBox QPushButton {{ min-width: 72px; }}
"""


# ================================================================ 글래스 위젯
def paint_backdrop(p, w, h):
    g = QLinearGradient(0, 0, w, h)
    g.setColorAt(0, COL['base0'])
    g.setColorAt(1, COL['base1'])
    p.fillRect(0, 0, w, h, g)
    m = max(w, h)
    for fx, fy, fr, color, alpha in BLOBS:
        rg = QRadialGradient(QPointF(fx * w, fy * h), fr * m)
        c0, c1 = QColor(color), QColor(color)
        c0.setAlpha(alpha)
        c1.setAlpha(0)
        rg.setColorAt(0, c0)
        rg.setColorAt(1, c1)
        p.fillRect(0, 0, w, h, rg)


class Backdrop(QWidget):
    """창 전체에 깔리는 은은한 빛 번짐 배경."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cache = None

    def resizeEvent(self, e):
        self._cache = None
        super().resizeEvent(e)

    def paintEvent(self, e):
        if self._cache is None or self._cache.size() != self.size() * self.devicePixelRatioF():
            dpr = self.devicePixelRatioF()
            pm = QPixmap(self.size() * dpr)
            pm.setDevicePixelRatio(dpr)
            p = QPainter(pm)
            paint_backdrop(p, self.width(), self.height())
            p.end()
            self._cache = pm
        p = QPainter(self)
        p.drawPixmap(0, 0, self._cache)


def paint_glass(p, r, radius, strength=1.0):
    """반투명 유리 판: 위가 더 밝은 채움 + 위쪽이 빛나는 테두리 + 안쪽 하이라이트."""
    path = QPainterPath()
    path.addRoundedRect(r, radius, radius)
    fill = QLinearGradient(r.topLeft(), r.bottomLeft())
    fill.setColorAt(0, QColor(255, 255, 255, int(30 * strength)))
    fill.setColorAt(0.35, QColor(255, 255, 255, int(15 * strength)))
    fill.setColorAt(1, QColor(255, 255, 255, int(10 * strength)))
    p.fillPath(path, fill)
    # 바깥 테두리: 위쪽은 빛을 받아 밝고 아래로 갈수록 옅어진다
    edge = QLinearGradient(r.topLeft(), r.bottomLeft())
    edge.setColorAt(0, QColor(255, 255, 255, 95))
    edge.setColorAt(0.25, QColor(255, 255, 255, 34))
    edge.setColorAt(0.8, QColor(255, 255, 255, 16))
    edge.setColorAt(1, QColor(255, 255, 255, 44))
    p.setPen(QPen(QBrush(edge), 1.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    # 안쪽 윗면 반사광
    inner = QPainterPath()
    ir = r.adjusted(1.5, 1.5, -1.5, -1.5)
    inner.addRoundedRect(ir, radius - 1.5, radius - 1.5)
    shine = QLinearGradient(ir.topLeft(), QPointF(ir.left(), ir.top() + min(60.0, ir.height() * 0.4)))
    shine.setColorAt(0, QColor(255, 255, 255, 38))
    shine.setColorAt(1, QColor(255, 255, 255, 0))
    p.setPen(QPen(QBrush(shine), 1.0))
    p.drawPath(inner)


class GlassPanel(QFrame):
    def __init__(self, radius=22, strength=1.0, parent=None):
        super().__init__(parent)
        self.radius, self.strength = radius, strength

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        # 아래로 떨어지는 옅은 그림자
        sh = QPainterPath()
        sh.addRoundedRect(r.adjusted(0, 2, 0, 0), self.radius, self.radius)
        p.fillPath(sh, QColor(0, 0, 0, 40))
        paint_glass(p, r, min(self.radius, r.height() / 2), self.strength)


class Divider(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(1)

    def paintEvent(self, e):
        p = QPainter(self)
        g = QLinearGradient(0, 0, self.width(), 0)
        g.setColorAt(0, QColor(255, 255, 255, 0))
        g.setColorAt(0.5, QColor(255, 255, 255, 40))
        g.setColorAt(1, QColor(255, 255, 255, 0))
        p.fillRect(self.rect(), g)


class ElideLabel(QLabel):
    """긴 경로를 가운데 줄임표로 줄여 보여 준다."""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._full = text
        self.setMinimumWidth(60)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, t):
        self._full = t
        self.setToolTip(t)
        self._elide()

    def resizeEvent(self, e):
        self._elide()
        super().resizeEvent(e)

    def _elide(self):
        fm = self.fontMetrics()
        super().setText(fm.elidedText(self._full, Qt.TextElideMode.ElideMiddle, max(10, self.width() - 4)))


class Switch(QAbstractButton):
    """iOS 스타일 토글."""

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setText(text)
        self._pos = 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.anim = QPropertyAnimation(self, b"knob", self)
        self.anim.setDuration(160)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def _get(self):
        return self._pos

    def _set(self, v):
        self._pos = v
        self.update()

    knob = Property(float, _get, _set)

    def set_now(self, on):
        self.blockSignals(True)
        self.setChecked(on)
        self.blockSignals(False)
        self._pos = 1.0 if on else 0.0
        self.update()

    def _animate(self, on):
        self.anim.stop()
        self.anim.setStartValue(self._pos)
        self.anim.setEndValue(1.0 if on else 0.0)
        self.anim.start()

    def sizeHint(self):
        fm = self.fontMetrics()
        return QSize(40 + 10 + fm.horizontalAdvance(self.text()) + 4, max(26, fm.height() + 6))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = 38.0, 22.0
        y = (self.height() - h) / 2
        track = QRectF(1, y, w, h)
        p.setPen(QPen(QColor(255, 255, 255, 40), 1))
        p.setBrush(blend(QColor(255, 255, 255, 36), COL['green'], self._pos))
        p.drawRoundedRect(track, h / 2, h / 2)
        kx = track.left() + 2 + self._pos * (w - h)
        knob = QRectF(kx, y + 2, h - 4, h - 4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 70))
        p.drawEllipse(knob.translated(0, 1))
        p.setBrush(QColor(255, 255, 255))
        p.drawEllipse(knob)
        p.setPen(COL['text'] if self.isEnabled() else COL['dim'])
        p.drawText(QRectF(w + 10, 0, self.width() - w - 10, self.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())


class Segmented(QFrame):
    changed = Signal(str)

    def __init__(self, items, current, parent=None):
        super().__init__(parent)
        self.setObjectName('seg')
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.buttons = {}
        for key, text in items:
            b = QPushButton(text)
            b.setObjectName('segbtn')
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setChecked(key == current)
            b.clicked.connect(lambda _=False, k=key: self.changed.emit(k))
            self.group.addButton(b)
            self.buttons[key] = b
            lay.addWidget(b)


class Toast(QLabel):
    """잠깐 떠올랐다 사라지는 유리 알림."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFont(ui_font(10, QFont.Weight.DemiBold))
        self.eff = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.eff)
        self.anim = QPropertyAnimation(self.eff, b"opacity", self)
        self.timer = QTimer(self, singleShot=True, timeout=self._fade_out)
        self.hide()

    def show_msg(self, text, bottom_gap=96):
        self.setText(text)
        fm = self.fontMetrics()
        w = fm.horizontalAdvance(text) + 56
        h = 44
        par = self.parentWidget()
        self.setGeometry((par.width() - w) // 2, par.height() - bottom_gap - h, w, h)
        self.show()
        self.raise_()
        self.anim.stop()
        self.anim.setDuration(180)
        self.anim.setStartValue(self.eff.opacity() if self.isVisible() else 0.0)
        self.anim.setEndValue(1.0)
        self.anim.start()
        self.timer.start(2600)

    def _fade_out(self):
        self.anim.stop()
        self.anim.setDuration(420)
        self.anim.setStartValue(1.0)
        self.anim.setEndValue(0.0)
        self.anim.start()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, r.height() / 2, r.height() / 2)
        p.fillPath(path, QColor(22, 28, 48, 225))
        paint_glass(p, r, r.height() / 2, 1.4)
        p.setPen(COL['text'])
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())


# ================================================================ 폴더 목록
class FolderDelegate(QStyledItemDelegate):
    def __init__(self, win):
        super().__init__(win)
        self.win = win

    def sizeHint(self, opt, idx):
        return QSize(120, 36)

    def paint(self, p, opt, idx):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(opt.rect).adjusted(2, 2, -4, -2)
        fidx = idx.data(Qt.ItemDataRole.UserRole)
        sel = bool(opt.state & QStyle.StateFlag.State_Selected)
        hover = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        if sel:
            g = QLinearGradient(r.topLeft(), r.bottomLeft())
            g.setColorAt(0, QColor(40, 150, 255, 235))
            g.setColorAt(1, QColor(10, 118, 240, 235))
            path = QPainterPath()
            path.addRoundedRect(r, 10, 10)
            p.fillPath(path, g)
            p.setPen(QPen(QColor(255, 255, 255, 70), 1))
            p.drawPath(path)
        elif hover:
            path = QPainterPath()
            path.addRoundedRect(r, 10, 10)
            p.fillPath(path, QColor(255, 255, 255, 20))
        win = self.win
        if fidx == -1:
            name, n, total, special = "★  선택한 이미지 모아보기", len(win.selected), None, True
        else:
            f = win.folders[fidx]
            name, n, total, special = f.display, win.sel_count.get(fidx, 0), len(f.assets), False
        fm = QFontMetrics(opt.font)
        badge = (str(n) if special else (f"✓ {n} / {total}" if n else str(total)))
        bf = QFont(opt.font)
        bf.setPointSizeF(opt.font.pointSizeF() - 0.5)
        if n or special:
            bf.setWeight(QFont.Weight.DemiBold)
        bfm = QFontMetrics(bf)
        bw = bfm.horizontalAdvance(badge) + 16
        br = QRectF(r.right() - bw - 6, r.center().y() - 10, bw, 20)
        if n or special:
            bp = QPainterPath()
            bp.addRoundedRect(br, 10, 10)
            if sel:
                p.fillPath(bp, QColor(255, 255, 255, 60))
            elif special:
                p.fillPath(bp, QColor(255, 214, 10, 40))
            else:
                p.fillPath(bp, QColor(10, 132, 255, 70))
        p.setFont(bf)
        p.setPen(QColor(255, 255, 255) if sel else (COL['yellow'] if special else
                                                     (QColor(150, 200, 255) if n else COL['dim'])))
        p.drawText(br, Qt.AlignmentFlag.AlignCenter, badge)
        tf = QFont(opt.font)
        if special:
            tf.setWeight(QFont.Weight.DemiBold)
        p.setFont(tf)
        tr = r.adjusted(12, 0, -(bw + 14), 0)
        p.setPen(QColor(255, 255, 255) if sel else (COL['yellow'] if special else
                                                     (QColor(150, 200, 255) if n else COL['text'])))
        p.drawText(tr, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   fm.elidedText(name, Qt.TextElideMode.ElideRight, int(tr.width())))
        p.restore()


# ================================================================ 썸네일 격자
class ThumbModel(QAbstractListModel):
    def __init__(self):
        super().__init__()
        self.assets = []
        self.rows = {}

    def set_assets(self, assets):
        self.beginResetModel()
        self.assets = list(assets)
        self.rows = {a.path: i for i, a in enumerate(self.assets)}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.assets)

    def data(self, idx, role=Qt.ItemDataRole.DisplayRole):
        if not idx.isValid():
            return None
        a = self.assets[idx.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return a.name
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{a.folder.display}/{a.name}"
        return None


def checker_brush(cell=7):
    pm = QPixmap(cell * 2, cell * 2)
    pm.fill(QColor(62, 66, 82))
    p = QPainter(pm)
    p.fillRect(0, 0, cell, cell, QColor(46, 50, 64))
    p.fillRect(cell, cell, cell, cell, QColor(46, 50, 64))
    p.end()
    return QBrush(pm)


class ThumbDelegate(QStyledItemDelegate):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.checker = checker_brush()

    def card_rect(self, cell):
        T = self.win.thumb_px
        cw, ch = T + 22, T + 52
        return QRectF(cell.x() + (cell.width() - cw) / 2, cell.y() + (cell.height() - ch) / 2, cw, ch)

    def check_rect(self, cell):
        c = self.card_rect(cell)
        return QRectF(c.left() + 10, c.top() + 10, 22, 22)

    def sizeHint(self, opt, idx):
        T = self.win.thumb_px
        return QSize(T + 30, T + 60)

    def paint(self, p, opt, idx):
        win = self.win
        a = win.model.assets[idx.row()]
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        T = win.thumb_px
        c = self.card_rect(QRectF(opt.rect))
        sel = win.is_selected(a)
        hover = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        cur = idx == win.view.currentIndex()

        card = QPainterPath()
        card.addRoundedRect(c, 16, 16)
        if sel:
            g = QLinearGradient(c.topLeft(), c.bottomLeft())
            g.setColorAt(0, QColor(10, 132, 255, 95))
            g.setColorAt(1, QColor(10, 132, 255, 45))
            p.fillPath(card, g)
        else:
            p.fillPath(card, QColor(255, 255, 255, 26 if hover else 14))
        paint_glass(p, c, 16, 0.6)
        if sel:
            p.setPen(QPen(QColor(80, 165, 255), 2))
            p.drawPath(card)
        if cur:
            p.setPen(QPen(QColor(255, 255, 255, 220), 1.6))
            p.drawRoundedRect(c.adjusted(-3, -3, 3, 3), 19, 19)

        # 이미지 칸
        box = QRectF(c.left() + 11, c.top() + 11, T, T)
        pm = win.get_thumb(a)
        if pm is not None:
            sz = pm.deviceIndependentSize()
            ir = QRectF(box.center().x() - sz.width() / 2, box.center().y() - sz.height() / 2,
                        sz.width(), sz.height())
            clip = QPainterPath()
            clip.addRoundedRect(ir, 6, 6)
            p.save()
            p.setClipPath(clip)
            p.fillRect(ir, self.checker)
            p.drawPixmap(ir.topLeft(), pm)
            p.restore()
        else:
            p.setPen(COL['red'] if win.thumb_failed(a) else COL['dim'])
            p.setFont(ui_font(8.5))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, "미리보기 불가" if win.thumb_failed(a) else "···")

        # 체크 원
        cr = self.check_rect(QRectF(opt.rect))
        if sel:
            p.setPen(QPen(QColor(255, 255, 255, 230), 1.5))
            p.setBrush(COL['accent'])
            p.drawEllipse(cr)
            pen = QPen(QColor(255, 255, 255), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                       Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            path = QPainterPath(QPointF(cr.left() + 6, cr.top() + 11.5))
            path.lineTo(cr.left() + 9.6, cr.top() + 15)
            path.lineTo(cr.left() + 16, cr.top() + 7.5)
            p.drawPath(path)
        else:
            p.setPen(QPen(QColor(255, 255, 255, 200 if hover else 150), 1.5))
            p.setBrush(QColor(0, 0, 0, 90))
            p.drawEllipse(cr)

        # 번호 배지
        text, kind = win.badge_for(a)
        if text:
            f = ui_font(8.5, QFont.Weight.Bold)
            fm = QFontMetrics(f)
            bw = fm.horizontalAdvance(text) + 14
            br = QRectF(c.right() - bw - 9, c.top() + 11, bw, 20)
            bp = QPainterPath()
            bp.addRoundedRect(br, 10, 10)
            if kind == 'warn':
                p.fillPath(bp, QColor(255, 214, 10, 225))
                tc = QColor(40, 30, 0)
            elif sel:
                p.fillPath(bp, QColor(10, 132, 255, 235))
                tc = QColor(255, 255, 255)
            else:
                p.fillPath(bp, QColor(10, 14, 28, 170))
                tc = QColor(235, 238, 245, 220)
            p.setPen(QPen(QColor(255, 255, 255, 60), 1))
            p.drawPath(bp)
            p.setFont(f)
            p.setPen(tc)
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, text)

        # 파일 이름
        nf = ui_font(8.8, QFont.Weight.DemiBold if sel else None)
        p.setFont(nf)
        p.setPen(QColor(255, 255, 255) if sel else COL['sub'])
        nr = QRectF(c.left() + 8, box.bottom() + 6, c.width() - 16, 22)
        p.drawText(nr, Qt.AlignmentFlag.AlignCenter,
                   QFontMetrics(nf).elidedText(a.name, Qt.TextElideMode.ElideMiddle, int(nr.width())))
        p.restore()


class ThumbView(QListView):
    toggleRequested = Signal(object)
    rangeRequested = Signal(int, int)
    contextRequested = Signal(object, QPoint)

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.anchor = 0
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(28)
        self.setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        self.setSpacing(0)
        self.empty_text = "왼쪽에서 폴더를 고르면 이미지가 여기에 표시됩니다."

    def update_grid(self):
        T = self.win.thumb_px
        base = T + 30
        vw = max(self.viewport().width(), base)
        cols = max(1, vw // base)
        self.setGridSize(QSize(vw // cols, T + 64))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.update_grid()

    def _hit_check(self, idx, pos):
        cr = self.win.delegate.check_rect(QRectF(self.visualRect(idx)))
        return cr.adjusted(-7, -7, 7, 7).contains(QPointF(pos))

    def mousePressEvent(self, e):
        self.setFocus()
        idx = self.indexAt(e.position().toPoint())
        if not idx.isValid() or e.button() != Qt.MouseButton.LeftButton:
            if e.button() == Qt.MouseButton.RightButton:
                super().mousePressEvent(e)
            return
        mods = e.modifiers()
        if mods & Qt.KeyboardModifier.ShiftModifier:
            self.rangeRequested.emit(self.anchor, idx.row())
            self.setCurrentIndex(idx)
            return
        self.setCurrentIndex(idx)
        self.anchor = idx.row()
        if self._hit_check(idx, e.position().toPoint()) or mods & Qt.KeyboardModifier.ControlModifier \
                or self.win.sw_click.isChecked():
            self.toggleRequested.emit(self.win.model.assets[idx.row()])

    def mouseDoubleClickEvent(self, e):
        idx = self.indexAt(e.position().toPoint())
        if not idx.isValid() or self._hit_check(idx, e.position().toPoint()) or self.win.sw_click.isChecked():
            return
        self.toggleRequested.emit(self.win.model.assets[idx.row()])

    def mouseMoveEvent(self, e):
        self.viewport().update()  # 호버 표시만 갱신 (드래그 선택 없음)

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            e.ignore()
            return
        super().keyPressEvent(e)
        if self.currentIndex().isValid() and k in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up,
                                                   Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End):
            self.anchor = self.currentIndex().row()

    def contextMenuEvent(self, e):
        idx = self.indexAt(e.pos())
        if idx.isValid():
            self.setCurrentIndex(idx)
            self.contextRequested.emit(self.win.model.assets[idx.row()], e.globalPos())

    def paintEvent(self, e):
        if self.model() is not None and self.model().rowCount() == 0:
            p = QPainter(self.viewport())
            p.setPen(COL['dim'])
            p.setFont(ui_font(11))
            p.drawText(self.viewport().rect().adjusted(20, 0, -20, -40),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty_text)
            return
        super().paintEvent(e)


# ================================================================ 미리보기
class PreviewPane(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.img = None        # QImage (원본을 적당히 줄인 것)
        self.backdrop = None   # QImage (아주 작게 줄여 흐린 것)
        self.message = "이미지를 고르면 크게 보여 줍니다"
        self._scaled = None
        self.checker = checker_brush(9)
        self.setMinimumHeight(220)

    def set_image(self, img, backdrop):
        self.img, self.backdrop, self._scaled = img, backdrop, None
        self.update()

    def set_message(self, text):
        self.img, self.backdrop, self._scaled, self.message = None, None, None, text
        self.update()

    def resizeEvent(self, e):
        self._scaled = None
        super().resizeEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(r, 18, 18)
        p.save()
        p.setClipPath(clip)
        if self.backdrop is not None:
            # 이미지 색을 흐리게 번진 배경 (앨범 아트 느낌)
            bw, bh = self.backdrop.width(), self.backdrop.height()
            s = max(r.width() / bw, r.height() / bh) * 1.25
            tw, th = bw * s, bh * s
            p.drawImage(QRectF(r.center().x() - tw / 2, r.center().y() - th / 2, tw, th), self.backdrop)
            p.fillRect(r, QColor(8, 12, 26, 120))
        else:
            p.fillRect(r, QColor(0, 0, 0, 50))
        p.restore()
        paint_glass(p, r, 18, 0.9)
        if self.img is None:
            p.setPen(COL['dim'])
            p.setFont(ui_font(10.5))
            p.drawText(self.rect().adjusted(16, 0, -16, 0), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                       self.message)
            return
        area = r.adjusted(22, 22, -22, -22)
        iw, ih = self.img.width(), self.img.height()
        s = min(area.width() / iw, area.height() / ih, 4.0)
        tw, th = iw * s, ih * s
        ir = QRectF(area.center().x() - tw / 2, area.center().y() - th / 2, tw, th)
        dpr = self.devicePixelRatioF()
        if self._scaled is None or self._scaled.width() != int(tw * dpr):
            self._scaled = QPixmap.fromImage(self.img.scaled(int(tw * dpr), int(th * dpr),
                                                             Qt.AspectRatioMode.IgnoreAspectRatio,
                                                             Qt.TransformationMode.SmoothTransformation))
            self._scaled.setDevicePixelRatio(dpr)
        # 그림자
        for i, a in ((10, 18), (6, 26), (3, 34)):
            sp = QPainterPath()
            sp.addRoundedRect(ir.adjusted(-i, -i + 4, i, i + 4), 10 + i, 10 + i)
            p.fillPath(sp, QColor(0, 0, 0, a))
        ip = QPainterPath()
        ip.addRoundedRect(ir, 10, 10)
        p.save()
        p.setClipPath(ip)
        p.fillRect(ir, self.checker)
        p.drawPixmap(ir.topLeft(), self._scaled)
        p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 60), 1))
        p.drawPath(ip)


# ================================================================ 신호 / 대화상자 도우미
class Bus(QObject):
    thumbReady = Signal(int, object, object)
    thumbFailed = Signal(int, object)
    previewReady = Signal(int, object, object, object, object)
    previewFailed = Signal(int, object, str)
    scanDone = Signal(int, object, float)
    scanError = Signal(int, str)
    progress = Signal(int, int, str)
    batchDone = Signal(object)


def _box(parent, icon, title, text, buttons):
    box = QMessageBox(parent)
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setText(text)
    made = [box.addButton(t, role) for t, role in buttons]
    if made:
        box.setDefaultButton(made[0])
    box.exec()
    return made.index(box.clickedButton()) if box.clickedButton() in made else -1


def ask(parent, title, text):
    return _box(parent, QMessageBox.Icon.Question, title, text,
                [("예", QMessageBox.ButtonRole.YesRole), ("아니요", QMessageBox.ButtonRole.NoRole)]) == 0


def info(parent, title, text):
    _box(parent, QMessageBox.Icon.Information, title, text, [("확인", QMessageBox.ButtonRole.AcceptRole)])


def warn(parent, title, text):
    _box(parent, QMessageBox.Icon.Warning, title, text, [("확인", QMessageBox.ButtonRole.AcceptRole)])


def error(parent, title, text):
    _box(parent, QMessageBox.Icon.Critical, title, text, [("확인", QMessageBox.ButtonRole.AcceptRole)])


def dark_titlebar(widget):
    try:
        import ctypes
        hwnd = int(widget.winId())
        on = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4)
        color = ctypes.c_int(0x0024110b)  # COLORREF(0x0b,0x11,0x24) — 배경 위쪽 색과 맞춘다
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(color), 4)
    except Exception:
        pass


def glass_popup(widget):
    """메뉴·드롭다운의 사각 테두리를 없애 둥근 모서리가 보이게 한다."""
    widget.setWindowFlags(widget.windowFlags() | Qt.WindowType.FramelessWindowHint |
                          Qt.WindowType.NoDropShadowWindowHint)
    widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)


class GlassCombo(QComboBox):
    def __init__(self, items, parent=None):
        super().__init__(parent)
        self.addItems(items)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        glass_popup(self.view().window())


# ================================================================ 복사 확인 창
class CopyDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("복사 전 확인")
        self.resize(980, 600)
        self.excluded = set()
        self.running = False
        self.items = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(12)
        head = GlassPanel(20)
        hl = QVBoxLayout(head)
        hl.setContentsMargins(18, 14, 18, 14)
        hl.setSpacing(8)
        t = QLabel("복사 전 확인")
        t.setObjectName('h1')
        hl.addWidget(t)
        self.lbl_dest = ElideLabel()
        self.lbl_dest.setObjectName('sub')
        hl.addWidget(self.lbl_dest)
        row = QHBoxLayout()
        row.setSpacing(10)
        l = QLabel("이름이 겹치면")
        l.setObjectName('sub')
        row.addWidget(l)
        self.cb_policy = GlassCombo([t for _, t in POLICIES])
        self.cb_policy.setCurrentIndex([k for k, _ in POLICIES].index(win.settings.get('policy', 'stop')))
        self.cb_policy.currentIndexChanged.connect(lambda _: self.rebuild())
        row.addWidget(self.cb_policy)
        tip = QLabel("행을 더블클릭하면 그 파일을 빼거나 다시 넣습니다.")
        tip.setObjectName('dim')
        row.addWidget(tip)
        row.addStretch(1)
        hl.addLayout(row)
        lay.addWidget(head)

        body = GlassPanel(20)
        bl = QVBoxLayout(body)
        bl.setContentsMargins(10, 8, 10, 10)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["상태", "원본 (상대 경로)", "저장될 이름", "비고"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(False)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.tree.setColumnWidth(0, 90)
        self.tree.setColumnWidth(2, 150)
        self.tree.setColumnWidth(3, 260)
        self.tree.itemDoubleClicked.connect(self._toggle_row)
        bl.addWidget(self.tree)
        lay.addWidget(body, 1)

        self.prog = QProgressBar()
        self.prog.setTextVisible(False)
        self.prog.hide()
        lay.addWidget(self.prog)
        self.lbl_prog = QLabel("")
        self.lbl_prog.setObjectName('sub')
        self.lbl_prog.hide()
        lay.addWidget(self.lbl_prog)

        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.lbl_sum = QLabel("")
        self.lbl_sum.setWordWrap(True)
        foot.addWidget(self.lbl_sum, 1)
        self.sw_open = Switch("끝나면 폴더 열기")
        self.sw_open.set_now(win.settings.get('open_after', True))
        foot.addWidget(self.sw_open)
        self.btn_cancel = QPushButton("취소")
        self.btn_cancel.clicked.connect(self.reject)
        foot.addWidget(self.btn_cancel)
        self.btn_run = QPushButton("복사 실행")
        self.btn_run.setObjectName('accent')
        self.btn_run.clicked.connect(self.start)
        foot.addWidget(self.btn_run)
        lay.addLayout(foot)
        self.rebuild()

    def showEvent(self, e):
        super().showEvent(e)
        dark_titlebar(self)

    def paintEvent(self, e):
        p = QPainter(self)
        paint_backdrop(p, self.width(), self.height())

    def policy(self):
        return POLICIES[self.cb_policy.currentIndex()][0]

    def rebuild(self):
        self.dest = self.win.dest_path()
        self.lbl_dest.setText(f"저장 폴더   {self.dest}")
        self.items = self.win.plan(self.policy(), self.excluded)
        self.tree.clear()
        labels = {'copy': "복사", 'overwrite': "덮어쓰기", 'skip': "건너뜀", 'blocked': "충돌", 'excluded': "제외함"}
        colors = {'copy': COL['green'], 'overwrite': COL['yellow'], 'skip': COL['dim'], 'blocked': COL['red'],
                  'excluded': COL['dim']}
        counts = {}
        first_bad = None
        for i, it in enumerate(self.items):
            a = it['asset']
            counts[it['action']] = counts.get(it['action'], 0) + 1
            rel = a.name if a.folder.rel == '.' else f"{a.folder.display}/{a.name}"
            row = QTreeWidgetItem([labels[it['action']], rel, it['name'] or "—", it['note']])
            row.setData(0, Qt.ItemDataRole.UserRole, i)
            row.setTextAlignment(0, Qt.AlignmentFlag.AlignCenter)
            c = colors[it['action']]
            for col in range(4):
                row.setForeground(col, QBrush(c if col in (0, 3) or it['action'] != 'copy' else COL['text']))
            f = row.font(0)
            f.setWeight(QFont.Weight.DemiBold)
            row.setFont(0, f)
            row.setFont(2, f)
            self.tree.addTopLevelItem(row)
            if it['action'] == 'blocked' and first_bad is None:
                first_bad = row
        n_go = counts.get('copy', 0) + counts.get('overwrite', 0)
        parts = [f"복사 {counts.get('copy', 0)}개"]
        for k, t in (('overwrite', "덮어쓰기"), ('skip', "건너뜀"), ('excluded', "제외")):
            if counts.get(k):
                parts.append(f"{t} {counts[k]}개")
        blocked = counts.get('blocked', 0)
        if blocked:
            parts.append(f"충돌 {blocked}개 — 해결해야 실행할 수 있습니다")
        self.lbl_sum.setText("  ·  ".join(parts))
        self.lbl_sum.setStyleSheet(f"color: {'#ff8a80' if blocked else '#f2f4fa'}; font-weight: 600;")
        self.btn_run.setText(f"복사 실행  ({n_go}개)")
        self.btn_run.setEnabled(bool(n_go) and not blocked and not self.running)
        if first_bad is not None:
            self.tree.scrollToItem(first_bad)

    def _toggle_row(self, item, _col):
        if self.running:
            return
        p = self.items[item.data(0, Qt.ItemDataRole.UserRole)]['asset'].path
        self.excluded.symmetric_difference_update({p})
        y = self.tree.verticalScrollBar().value()
        self.rebuild()
        self.tree.verticalScrollBar().setValue(y)

    def start(self):
        if self.running:
            return
        fresh = self.win.plan(self.policy(), self.excluded)
        if not same_path(self.dest, self.win.dest_path()) or \
                [(i['name'], i['action']) for i in fresh] != [(i['name'], i['action']) for i in self.items]:
            self.rebuild()
            info(self, "다시 확인", "저장 폴더 내용이 바뀌어 목록을 다시 계산했습니다.\n확인한 뒤 다시 실행해 주세요.")
            return
        self.win.settings['policy'] = self.policy()
        self.win.settings['open_after'] = self.sw_open.isChecked()
        self.running = True
        for w in (self.btn_run, self.btn_cancel, self.cb_policy):
            w.setEnabled(False)
        self.prog.show()
        self.lbl_prog.show()
        self.prog.setRange(0, max(1, sum(1 for i in self.items if i['action'] in ('copy', 'overwrite'))))
        self.prog.setValue(0)
        bus = self.win.bus
        bus.progress.connect(self.on_progress)
        items, dest = self.items, self.dest
        threading.Thread(target=lambda: bus.batchDone.emit(run_batch(items, dest, bus.progress.emit)),
                         daemon=True).start()

    def on_progress(self, n, total, name):
        self.prog.setRange(0, max(total, 1))
        self.prog.setValue(n)
        self.lbl_prog.setText(f"{n} / {total}   ·   {name}")

    def finish(self, res):
        self.running = False
        try:
            self.win.bus.progress.disconnect(self.on_progress)
        except Exception:
            pass
        if res['errors']:
            msg = f"복사 {res['ok']}개"
            if res['skip']:
                msg += f", 건너뜀 {res['skip']}개"
            if res['fail']:
                msg += f", 실패 {res['fail']}개"
            msg += "\n\n" + "\n".join(f"· {s} → {d}: {why}" for s, d, why in res['errors'][:12])
            if len(res['errors']) > 12:
                msg += f"\n… 외 {len(res['errors']) - 12}건 (로그 파일 참고)"
            (warn if res['fail'] else info)(self, "복사 결과", msg)
        if self.sw_open.isChecked() and res['ok']:
            try:
                os.startfile(res['dest'])
            except Exception:
                pass
        self.accept()

    def reject(self):
        if not self.running:
            super().reject()

    def closeEvent(self, e):
        if self.running:
            e.ignore()
        else:
            super().closeEvent(e)


# ================================================================ 메인 창
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.sdir = settings_dir()
        self.settings_path = os.path.join(self.sdir, 'settings.json')
        self.undo_path = os.path.join(self.sdir, 'last_batch.json')
        self.settings = self._load_settings()

        self.source_dir = ""
        self.dest_dir = ""
        self.folders = []
        self.selected = OrderedDict()
        self.sel_count = {}
        self.view_kind = None          # ('folder', idx) | ('sel',)
        self.thumbs = OrderedDict()
        self.pending = set()
        self.failed = set()
        self.thumb_gen = 0
        self.scan_gen = 0
        self.preview_gen = 0
        self.preview_asset = None
        self.pv_dims = {}
        self._seq_cache = None
        self._rules_cache = Rules()
        self._keep_sel = set()
        self.dialog = None
        self.pool = ThreadPoolExecutor(max_workers=3)

        self.bus = Bus()
        self.bus.thumbReady.connect(self._on_thumb)
        self.bus.thumbFailed.connect(self._on_thumb_fail)
        self.bus.previewReady.connect(self._on_preview)
        self.bus.previewFailed.connect(self._on_preview_fail)
        self.bus.scanDone.connect(self._on_scan_done)
        self.bus.scanError.connect(self._on_scan_error)
        self.bus.batchDone.connect(self._on_batch_done)

        self.setWindowTitle(f"{APP_NAME} {VERSION}")
        self.thumb_size_key = self.settings.get('thumb', 'M')
        self._build()
        self._shortcuts()
        geo = self.settings.get('geometry')
        if geo and len(geo) == 4:
            self.setGeometry(*geo)
        else:
            self.resize(1420, 880)

        if self.settings.get('dest'):
            self.set_dest(self.settings['dest'], save=False)
        else:
            self._refresh_dest_label()
        src = self.settings.get('src')
        if src and os.path.isdir(src):
            QTimer.singleShot(80, lambda: self.set_source(src))
        self._update_undo_button()
        self.on_rules_changed()

    # ---------------------------------------------------------- 설정
    def _load_settings(self):
        try:
            with open(self.settings_path, encoding='utf-8-sig') as f:
                return json.load(f)
        except Exception:
            return {}

    def save_settings(self):
        r = self.rules()
        g = self.geometry()
        self.settings.update({
            'src': self.source_dir, 'dest': self.dest_dir, 'sort': self.cb_sort.currentText(),
            'thumb': self.thumb_size_key, 'mode': r.mode, 'pad': r.pad, 'padn': r.padn, 'start': r.start,
            'nonum': r.nonum, 'auto_next': self.sw_next.isChecked(), 'one_per_folder': self.sw_one.isChecked(),
            'click_select': self.sw_click.isChecked(), 'geometry': [g.x(), g.y(), g.width(), g.height()],
            'splitter': self.splitter.sizes(),
        })
        try:
            with open(self.settings_path, 'w', encoding='utf-8') as f:
                json.dump(self.settings, f, ensure_ascii=False, indent=2)
        except Exception:
            logging.exception("설정 저장 실패")

    # ---------------------------------------------------------- 화면 구성
    @property
    def thumb_px(self):
        return THUMB_SIZES.get(self.thumb_size_key, 136)

    def _lbl(self, text, obj=None):
        l = QLabel(text)
        if obj:
            l.setObjectName(obj)
        return l

    def _btn(self, text, icon=None, slot=None, obj=None, tip=None):
        b = QPushButton(text)
        if icon:
            b.setIcon(glyph_icon(icon))
            b.setIconSize(QSize(15, 15))
        if obj:
            b.setObjectName(obj)
        if slot:
            b.clicked.connect(slot)
        if tip:
            b.setToolTip(tip)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        return b

    def _build(self):
        central = Backdrop()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 16)
        root.setSpacing(12)

        # 상단 바 ------------------------------------------------
        top = GlassPanel(24)
        tl = QHBoxLayout(top)
        tl.setContentsMargins(18, 10, 12, 10)
        tl.setSpacing(10)
        dot = QLabel()
        dot.setFixedSize(14, 14)
        dot.setStyleSheet("background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #5ac8fa, stop:1 #5e5ce6);"
                          "border-radius: 7px; border: 1px solid rgba(255,255,255,0.5);")
        tl.addWidget(dot)
        tl.addWidget(self._lbl(APP_NAME, 'appTitle'))
        tl.addSpacing(8)
        tl.addWidget(self._btn("상위 폴더", 'folder', self.choose_src))
        self.lbl_src = ElideLabel()
        self.lbl_src.setObjectName('pathEmpty')
        tl.addWidget(self.lbl_src, 1)
        tl.addWidget(self._btn("", 'refresh', self.rescan, 'iconBtn', "다시 읽기 (F5)"))
        tl.addSpacing(10)
        tl.addWidget(self._btn("저장 폴더", 'save', self.choose_dest))
        self.lbl_dest = ElideLabel()
        tl.addWidget(self.lbl_dest, 1)
        tl.addWidget(self._btn("", 'open', self.open_dest, 'iconBtn', "저장 폴더 열기"))
        root.addWidget(top)

        # 가운데 3단 ----------------------------------------------
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setHandleWidth(12)
        self.splitter.setChildrenCollapsible(False)
        root.addWidget(self.splitter, 1)

        # 왼쪽: 폴더
        left = GlassPanel(24)
        left.setMinimumWidth(240)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(14, 16, 10, 12)
        ll.setSpacing(10)
        hl = QHBoxLayout()
        hl.addWidget(self._lbl("폴더", 'h2'))
        hl.addStretch(1)
        self.lbl_folders = self._lbl("", 'dim')
        hl.addWidget(self.lbl_folders)
        ll.addLayout(hl)
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("폴더 이름 검색   Ctrl+F")
        self.ed_search.addAction(glyph_icon('search', 14, COL['sub']), QLineEdit.ActionPosition.LeadingPosition)
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.textChanged.connect(lambda _: self.refresh_folder_list())
        ll.addWidget(self.ed_search)
        self.sw_unsel = Switch("아직 안 고른 폴더만")
        self.sw_unsel.toggled.connect(lambda _: self.refresh_folder_list())
        ll.addWidget(self.sw_unsel)
        self.flist = QListWidget()
        self.flist.setItemDelegate(FolderDelegate(self))
        self.flist.setMouseTracking(True)
        self.flist.setUniformItemSizes(True)
        self.flist.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.flist.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.flist.viewport().setAutoFillBackground(False)
        self.flist.currentRowChanged.connect(self.on_folder_changed)
        ll.addWidget(self.flist, 1)
        self.splitter.addWidget(left)

        # 가운데: 썸네일
        center = GlassPanel(24)
        cl = QVBoxLayout(center)
        cl.setContentsMargins(18, 16, 12, 12)
        cl.setSpacing(10)
        th = QHBoxLayout()
        th.setSpacing(10)
        self.lbl_view = self._lbl("이미지", 'h1')
        th.addWidget(self.lbl_view)
        self.lbl_view_sub = self._lbl("", 'sub')
        th.addWidget(self.lbl_view_sub, 0, Qt.AlignmentFlag.AlignBottom)
        th.addStretch(1)
        cl.addLayout(th)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self._btn("모두 선택", 'select', lambda: self.set_selected(self.model.assets, True),
                                tip="Ctrl+A"))
        bar.addWidget(self._btn("모두 해제", None, lambda: self.set_selected(self.model.assets, False),
                                tip="Ctrl+D"))
        bar.addStretch(1)
        self.cb_sort = GlassCombo(SORTS)
        s = self.settings.get('sort')
        self.cb_sort.setCurrentIndex(SORTS.index(s) if s in SORTS else 0)
        self.cb_sort.currentIndexChanged.connect(lambda _: self.reload_view(keep_focus=True))
        bar.addWidget(self.cb_sort)
        self.seg = Segmented([('S', "작게"), ('M', "보통"), ('L', "크게")], self.thumb_size_key)
        self.seg.changed.connect(self.on_thumb_size)
        bar.addWidget(self.seg)
        cl.addLayout(bar)

        self.model = ThumbModel()
        self.view = ThumbView(self)
        self.delegate = ThumbDelegate(self)
        self.view.setItemDelegate(self.delegate)
        self.view.setModel(self.model)
        self.view.selectionModel().currentChanged.connect(self.on_current_changed)
        self.view.toggleRequested.connect(self.toggle)
        self.view.rangeRequested.connect(self.on_range)
        self.view.contextRequested.connect(self.show_context_menu)
        cl.addWidget(self.view, 1)

        opt = QHBoxLayout()
        opt.setSpacing(18)
        self.sw_one = Switch("폴더당 1장만")
        self.sw_one.set_now(self.settings.get('one_per_folder', False))
        self.sw_next = Switch("고르면 다음 폴더로")
        self.sw_next.set_now(self.settings.get('auto_next', False))
        self.sw_click = Switch("클릭만으로 선택")
        self.sw_click.set_now(self.settings.get('click_select', False))
        for w in (self.sw_one, self.sw_next, self.sw_click):
            opt.addWidget(w)
        opt.addStretch(1)
        cl.addLayout(opt)
        cl.addWidget(self._lbl("체크 원·더블클릭·Space 선택     방향키 이동     PgUp / PgDn 폴더 이동     "
                               "Shift+클릭 범위     Ctrl+A / D 모두 선택·해제", 'dim'))
        self.splitter.addWidget(center)

        # 오른쪽: 미리보기 + 이름 규칙
        right = GlassPanel(24)
        right.setMinimumWidth(330)
        rl = QVBoxLayout(right)
        rl.setContentsMargins(16, 16, 16, 16)
        rl.setSpacing(10)
        rl.addWidget(self._lbl("미리보기", 'h2'))
        self.preview = PreviewPane()
        rl.addWidget(self.preview, 1)
        self.lbl_pv_name = self._lbl("", 'h3')
        rl.addWidget(self.lbl_pv_name)
        self.lbl_pv_meta = self._lbl("", 'sub')
        rl.addWidget(self.lbl_pv_meta)
        pr = QHBoxLayout()
        pr.setSpacing(8)
        self.lbl_result = self._lbl("", 'pillMute')
        pr.addWidget(self.lbl_result)
        pr.addStretch(1)
        self.btn_pv_toggle = self._btn("선택", 'check', self.toggle_current, tip="Space")
        pr.addWidget(self.btn_pv_toggle)
        pr.addWidget(self._btn("", 'reveal', lambda: self.reveal(self.preview_asset), 'iconBtn',
                               "탐색기에서 위치 보기"))
        rl.addLayout(pr)
        rl.addSpacing(4)
        rl.addWidget(Divider())
        rl.addSpacing(2)
        rl.addWidget(self._lbl("저장 이름 규칙", 'h2'))
        g = QGridLayout()
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(8)
        self.cb_mode = GlassCombo([t for _, t in RULE_MODES])
        self.cb_mode.setCurrentIndex(self._idx(RULE_MODES, self.settings.get('mode')))
        self.cb_pad = GlassCombo([t for _, t in PAD_MODES])
        self.cb_pad.setCurrentIndex(self._idx(PAD_MODES, self.settings.get('pad')))
        self.sp_padn = QSpinBox()
        self.sp_padn.setRange(1, 8)
        self.sp_padn.setValue(int(self.settings.get('padn', 3)))
        self.sp_padn.setSuffix(" 자리")
        self.sp_padn.setFixedWidth(96)
        self.sp_start = QSpinBox()
        self.sp_start.setRange(0, 999999)
        self.sp_start.setValue(int(self.settings.get('start', 1)))
        for sp in (self.sp_padn, self.sp_start):
            sp.lineEdit().setTextMargins(6, 0, 0, 0)
            sp.setButtonSymbols(QSpinBox.ButtonSymbols.UpDownArrows)
        self.cb_nonum = GlassCombo([t for _, t in NONUM_MODES])
        self.cb_nonum.setCurrentIndex(self._idx(NONUM_MODES, self.settings.get('nonum')))
        rows = [("번호 가져오기", self.cb_mode, None), ("자릿수", self.cb_pad, self.sp_padn),
                ("시작 번호", self.sp_start, None), ("번호 없는 파일", self.cb_nonum, None)]
        self.rule_labels = []
        for r, (t, w1, w2) in enumerate(rows):
            lb = self._lbl(t, 'sub')
            self.rule_labels.append(lb)
            g.addWidget(lb, r, 0)
            if w2 is None:
                g.addWidget(w1, r, 1, 1, 2)
            else:
                g.addWidget(w1, r, 1)
                g.addWidget(w2, r, 2)
        g.setColumnStretch(1, 1)
        rl.addLayout(g)
        self.lbl_example = self._lbl("", 'dim')
        self.lbl_example.setWordWrap(True)
        rl.addWidget(self.lbl_example)
        for w in (self.cb_mode, self.cb_pad, self.cb_nonum):
            w.currentIndexChanged.connect(lambda _: self.on_rules_changed())
        for w in (self.sp_padn, self.sp_start):
            w.valueChanged.connect(lambda _: self.on_rules_changed())
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setStretchFactor(2, 1)
        sizes = self.settings.get('splitter')
        self.splitter.setSizes(sizes if sizes and len(sizes) == 3 else [280, 760, 400])

        # 하단 캡슐 바 --------------------------------------------
        bottom = GlassPanel(28, 1.3)
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(22, 9, 9, 9)
        bl.setSpacing(10)
        self.lbl_status = self._lbl("선택한 이미지 없음", 'status')
        bl.addWidget(self.lbl_status)
        self.chip_dup = self._lbl("", 'chip')
        self.chip_nonum = self._lbl("", 'chip')
        bl.addWidget(self.chip_dup)
        bl.addWidget(self.chip_nonum)
        bl.addStretch(1)
        self.btn_undo = self._btn("마지막 복사 되돌리기", 'undo', self.undo_last, tip="Ctrl+Z")
        bl.addWidget(self.btn_undo)
        bl.addWidget(self._btn("선택 전체 해제", 'clear', self.clear_selection))
        self.btn_copy = self._btn("복사 준비", 'next', self.open_copy_dialog, 'accent', "Ctrl+Enter")
        self.btn_copy.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        bl.addWidget(self.btn_copy)
        root.addWidget(bottom)

        self.toast = Toast(central)
        self._clear_preview()
        self.update_status()

    @staticmethod
    def _idx(pairs, key):
        keys = [k for k, _ in pairs]
        return keys.index(key) if key in keys else 0

    def _shortcuts(self):
        def sc(seq, fn):
            s = QShortcut(QKeySequence(seq), self)
            s.activated.connect(fn)
            return s

        sc("Space", self.toggle_current)
        sc("PgUp", lambda: self.step_folder(-1))
        sc("PgDown", lambda: self.step_folder(1))
        sc("Ctrl+A", lambda: self.set_selected(self.model.assets, True))
        sc("Ctrl+D", lambda: self.set_selected(self.model.assets, False))
        sc("Ctrl+F", lambda: (self.ed_search.setFocus(), self.ed_search.selectAll()))
        sc("Ctrl+Return", self.open_copy_dialog)
        sc("Ctrl+Enter", self.open_copy_dialog)
        sc("Ctrl+Z", self.undo_last)
        sc("F5", self.rescan)
        sc("Escape", lambda: self.view.setFocus())

    def showEvent(self, e):
        super().showEvent(e)
        dark_titlebar(self)

    # ---------------------------------------------------------- 폴더 지정 / 스캔
    def choose_src(self):
        d = QFileDialog.getExistingDirectory(self, "상위 폴더 선택", self.source_dir or "")
        if d:
            self.set_source(d)

    def choose_dest(self):
        d = QFileDialog.getExistingDirectory(self, "저장 폴더 선택", self.dest_dir or self.source_dir or "")
        if d:
            self.set_dest(d)

    def set_dest(self, d, save=True):
        self.dest_dir = os.path.normpath(d)
        self._refresh_dest_label()
        if save:
            self.save_settings()
        if self.source_dir and is_inside(self.dest_dir, self.source_dir):
            self.rescan()

    def _refresh_dest_label(self):
        if self.dest_dir:
            self.lbl_dest.setText(self.dest_dir)
            self.lbl_dest.setObjectName('path')
        else:
            t = (f"지정 안 함 → {os.path.join(self.source_dir, 'Collected_Images')}" if self.source_dir
                 else "복사할 폴더를 지정하세요  (기본: 상위 폴더 안 Collected_Images)")
            self.lbl_dest.setText(t)
            self.lbl_dest.setObjectName('pathEmpty')
        self.lbl_dest.style().unpolish(self.lbl_dest)
        self.lbl_dest.style().polish(self.lbl_dest)

    def dest_path(self):
        return self.dest_dir or os.path.join(self.source_dir, "Collected_Images")

    def open_dest(self):
        d = self.dest_path() if (self.source_dir or self.dest_dir) else ""
        if d and os.path.isdir(d):
            os.startfile(d)
        else:
            self.toast.show_msg("저장 폴더가 아직 없습니다")

    def set_source(self, d):
        d = os.path.normpath(d)
        if self.selected and not same_path(d, self.source_dir or ".") and \
                not ask(self, "확인", f"선택한 {len(self.selected)}개가 해제됩니다. 상위 폴더를 바꿀까요?"):
            return
        self.source_dir = d
        self.lbl_src.setText(d)
        self.lbl_src.setObjectName('path')
        self.lbl_src.style().unpolish(self.lbl_src)
        self.lbl_src.style().polish(self.lbl_src)
        self._refresh_dest_label()
        self.save_settings()
        self.start_scan(keep_selection=False)

    def rescan(self):
        if self.source_dir:
            self.start_scan(keep_selection=True)

    def start_scan(self, keep_selection):
        self.scan_gen += 1
        gen = self.scan_gen
        self._keep_sel = set(self.selected) if keep_selection else set()
        self.lbl_folders.setText("읽는 중…")
        self.view.empty_text = "폴더를 읽는 중…"
        self.model.set_assets([])
        self.lbl_view.setText("이미지")
        self.lbl_view_sub.setText("")
        self._clear_preview()
        src, dest = self.source_dir, self.dest_path()

        def work():
            t = time.time()
            try:
                self.bus.scanDone.emit(gen, scan_tree(src, exclude=dest), time.time() - t)
            except Exception as e:
                logging.exception("스캔 실패")
                self.bus.scanError.emit(gen, str(e))

        threading.Thread(target=work, daemon=True).start()

    def _on_scan_error(self, gen, msg):
        if gen == self.scan_gen:
            self.lbl_folders.setText("읽기 실패")
            error(self, "오류", f"폴더를 읽는 중 문제가 생겼습니다.\n{msg}")

    def _on_scan_done(self, gen, folders, elapsed):
        if gen != self.scan_gen:
            return
        self.folders = folders
        self.thumbs.clear()
        self.pending.clear()
        self.failed.clear()
        self.thumb_gen += 1
        self.selected.clear()
        self.sel_count = {}
        by_path = {a.path: a for f in folders for a in f.assets}
        for p in self._keep_sel:
            if p in by_path:
                self._add_sel(by_path[p])
        self._seq_cache = None
        self.view_kind = None
        total = sum(len(f.assets) for f in folders)
        self.lbl_folders.setText(f"{len(folders)}개 폴더 · {total}장")
        self.view.empty_text = ("이 폴더 아래에는 이미지가 없습니다." if not folders
                                else "왼쪽에서 폴더를 고르세요.   PgDn 으로 첫 폴더 열기")
        self.refresh_folder_list()
        if not folders:
            warn(self, "안내", "선택한 폴더 아래에 이미지 파일이 없습니다.")
        elif self.flist.count() > 1:
            self.flist.setCurrentRow(1)
        self.update_status()

    # ---------------------------------------------------------- 폴더 목록
    def refresh_folder_list(self):
        cur = self.flist.currentItem()
        cur_id = cur.data(Qt.ItemDataRole.UserRole) if cur else None
        self.flist.blockSignals(True)
        self.flist.clear()
        if self.folders:
            q = self.ed_search.text().strip().casefold()
            only = self.sw_unsel.isChecked()
            it = QListWidgetItem("선택한 이미지")
            it.setData(Qt.ItemDataRole.UserRole, -1)
            self.flist.addItem(it)
            for f in self.folders:
                if q and q not in f.display.casefold():
                    continue
                if only and self.sel_count.get(f.idx):
                    continue
                it = QListWidgetItem(f.display)
                it.setData(Qt.ItemDataRole.UserRole, f.idx)
                self.flist.addItem(it)
        restored = False
        if cur_id is not None:
            for i in range(self.flist.count()):
                if self.flist.item(i).data(Qt.ItemDataRole.UserRole) == cur_id:
                    self.flist.setCurrentRow(i)
                    self.flist.scrollToItem(self.flist.item(i))
                    restored = True
                    break
        self.flist.blockSignals(False)
        if not restored and cur_id is not None:
            self.flist.setCurrentRow(-1)

    def on_folder_changed(self, row):
        if row < 0:
            return
        fid = self.flist.item(row).data(Qt.ItemDataRole.UserRole)
        self.view_kind = ('sel',) if fid == -1 else ('folder', fid)
        self.reload_view()

    def step_folder(self, d):
        n = self.flist.count()
        if n <= 1:
            return
        row = self.flist.currentRow()
        if row <= 0:
            nxt = 1 if d > 0 else n - 1
        else:
            nxt = row + d
        if 1 <= nxt < n:
            self.flist.setCurrentRow(nxt)
            self.flist.scrollToItem(self.flist.item(nxt))
            self.view.setFocus()

    # ---------------------------------------------------------- 보기
    def sorted_assets(self, assets):
        i = self.cb_sort.currentIndex()
        if i == 0:
            return sorted(assets, key=lambda a: natural_key(a.name))
        if i == 1:
            return sorted(assets, key=lambda a: natural_key(a.name), reverse=True)
        if i == 2:
            return sorted(assets, key=lambda a: a.mtime, reverse=True)
        if i == 3:
            return sorted(assets, key=lambda a: a.mtime)
        return sorted(assets, key=lambda a: a.size, reverse=True)

    def _update_view_title(self):
        if not self.view_kind:
            return
        if self.view_kind[0] == 'sel':
            self.lbl_view.setText("선택한 이미지")
            self.lbl_view_sub.setText(f"{len(self.selected)}장 · 폴더 {len(self.sel_count)}곳")
        else:
            f = self.folders[self.view_kind[1]]
            n = self.sel_count.get(f.idx, 0)
            self.lbl_view.setText(f.display)
            self.lbl_view_sub.setText(f"{len(f.assets)}장" + (f"  ·  {n}장 선택" if n else ""))

    def reload_view(self, keep_focus=False):
        if not self.view_kind:
            return
        keep = self.current_asset() if keep_focus else None
        if self.view_kind[0] == 'sel':
            assets = self.selected_in_order()
            self.view.empty_text = "아직 고른 이미지가 없습니다."
        else:
            assets = self.sorted_assets(self.folders[self.view_kind[1]].assets)
            self.view.empty_text = "이미지가 없습니다."
        self._update_view_title()
        self.thumb_gen += 1
        self.pending.clear()
        self.model.set_assets(assets)
        self.view.update_grid()
        self.view.scrollToTop()
        row = self.model.rows.get(keep.path, 0) if keep else 0
        if assets:
            self.view.setCurrentIndex(self.model.index(row))
            self.view.anchor = row
        else:
            self._clear_preview()

    def on_thumb_size(self, key):
        self.thumb_size_key = key
        self.thumb_gen += 1
        self.pending.clear()
        self.view.update_grid()
        self.view.doItemsLayout()
        self.view.viewport().update()

    def current_asset(self):
        idx = self.view.currentIndex()
        return self.model.assets[idx.row()] if idx.isValid() and idx.row() < len(self.model.assets) else None

    # ---------------------------------------------------------- 썸네일
    def _tkey(self, a):
        return (a.path, a.mtime, self.thumb_px)

    def thumb_failed(self, a):
        return a.path in self.failed

    def get_thumb(self, a):
        k = self._tkey(a)
        pm = self.thumbs.get(k)
        if pm is not None:
            self.thumbs.move_to_end(k)
            return pm
        if k not in self.pending and a.path not in self.failed:
            self.pending.add(k)
            gen = self.thumb_gen
            dpr = self.devicePixelRatioF()
            px = int(self.thumb_px * dpr)

            def job():
                if gen != self.thumb_gen:
                    return
                try:
                    im, _ = load_rgba(a.path, (px, px))
                    self.bus.thumbReady.emit(gen, k, to_qimage(im))
                except Exception:
                    self.bus.thumbFailed.emit(gen, k)

            self.pool.submit(job)
        return None

    def _on_thumb(self, gen, key, qimg):
        self.pending.discard(key)
        pm = QPixmap.fromImage(qimg)
        pm.setDevicePixelRatio(self.devicePixelRatioF())
        self.thumbs[key] = pm
        while len(self.thumbs) > 1200:
            self.thumbs.popitem(last=False)
        row = self.model.rows.get(key[0])
        if row is not None and key[2] == self.thumb_px:
            self.view.update(self.model.index(row))

    def _on_thumb_fail(self, gen, key):
        self.pending.discard(key)
        self.failed.add(key[0])
        row = self.model.rows.get(key[0])
        if row is not None:
            self.view.update(self.model.index(row))

    # ---------------------------------------------------------- 선택
    def is_selected(self, a):
        return a.path in self.selected

    def _add_sel(self, a):
        if a.path not in self.selected:
            self.selected[a.path] = a
            self.sel_count[a.folder.idx] = self.sel_count.get(a.folder.idx, 0) + 1

    def _del_sel(self, a):
        if self.selected.pop(a.path, None) is not None:
            self.sel_count[a.folder.idx] -= 1
            if not self.sel_count[a.folder.idx]:
                del self.sel_count[a.folder.idx]

    def set_selected(self, assets, value, from_toggle=False):
        changed = False
        for a in list(assets):
            if value and not self.is_selected(a):
                if self.sw_one.isChecked():
                    for other in [o for o in self.selected.values() if o.folder is a.folder]:
                        self._del_sel(other)
                self._add_sel(a)
                changed = True
            elif not value and self.is_selected(a):
                self._del_sel(a)
                changed = True
        if not changed:
            return
        self._seq_cache = None
        self.flist.viewport().update()
        self.view.viewport().update()
        self._update_view_title()
        self.update_status()
        self._refresh_preview_text()
        if from_toggle and value and self.sw_next.isChecked() and self.view_kind and self.view_kind[0] == 'folder':
            QTimer.singleShot(200, lambda: self.step_folder(1))
        if self.sw_unsel.isChecked() and value:
            QTimer.singleShot(260, self.refresh_folder_list)

    def toggle(self, a):
        self.set_selected([a], not self.is_selected(a), from_toggle=True)

    def toggle_current(self):
        a = self.current_asset()
        if a:
            self.toggle(a)

    def on_range(self, a, b):
        lo, hi = sorted((a, b))
        self.set_selected(self.model.assets[lo:hi + 1], True)

    def clear_selection(self):
        if not self.selected:
            return
        if len(self.selected) > 5 and not ask(self, "확인", f"선택한 {len(self.selected)}개를 모두 해제할까요?"):
            return
        self.selected.clear()
        self.sel_count.clear()
        self._seq_cache = None
        self.refresh_folder_list()
        if self.view_kind and self.view_kind[0] == 'sel':
            self.reload_view()
        self.view.viewport().update()
        self._update_view_title()
        self.update_status()
        self._refresh_preview_text()

    def selected_in_order(self):
        return sorted(self.selected.values(), key=lambda a: (a.folder.nkey, natural_key(a.name)))

    def update_status(self):
        n = len(self.selected)
        if not n:
            self.lbl_status.setText("선택한 이미지 없음")
            self.lbl_status.setStyleSheet("color: rgba(235,238,245,0.55);")
            self.chip_dup.hide()
            self.chip_nonum.hide()
        else:
            self.lbl_status.setText(f"{n}장 선택  ·  폴더 {len(self.sel_count)}곳")
            self.lbl_status.setStyleSheet("")
            items = self.plan('stop', set(), check_dest=False)
            dup = sum(1 for i in items if i['action'] == 'blocked')
            nonum = sum(1 for i in items if i['note'] == "번호 없음")
            self.chip_dup.setText(f"⚠ 이름 중복 {dup}")
            self.chip_dup.setVisible(bool(dup))
            self.chip_nonum.setText(f"⚠ 번호 없음 {nonum}")
            self.chip_nonum.setVisible(bool(nonum))
        self.btn_copy.setText(f"복사 준비  {n}" if n else "복사 준비")
        self.btn_copy.setEnabled(bool(n))

    # ---------------------------------------------------------- 이름 규칙
    def rules(self):
        return Rules(RULE_MODES[max(self.cb_mode.currentIndex(), 0)][0],
                     PAD_MODES[max(self.cb_pad.currentIndex(), 0)][0],
                     self.sp_padn.value(), self.sp_start.value(),
                     NONUM_MODES[max(self.cb_nonum.currentIndex(), 0)][0])

    def plan(self, policy, excluded, check_dest=True):
        return build_plan(self.selected_in_order(), self.dest_path(), self.rules(), policy, excluded, check_dest)

    def badge_for(self, a):
        r = self._rules_cache
        if r.mode == 'seq':
            if not self.is_selected(a):
                return "", 'dim'
            if self._seq_cache is None:
                self._seq_cache = r.seq_numbers(self.selected_in_order())
            return f"#{self._seq_cache.get(a.path, '?')}", 'ok'
        num = r.number_for(a)
        return ("번호 없음", 'warn') if num is None else (num, 'ok')

    def on_rules_changed(self):
        self._rules_cache = self.rules()
        self._seq_cache = None
        r = self._rules_cache
        seq = r.mode == 'seq'
        self.sp_start.setEnabled(seq)
        self.rule_labels[2].setEnabled(seq)
        self.sp_padn.setEnabled(r.pad == 'pad')
        self.cb_nonum.setEnabled(not seq)
        a = self.preview_asset or (self.model.assets[0] if self.model.assets else None)
        if a is None:
            ex = {"file_lead": "012_sword_v2.png  →  012.png", "file_any": "sword_012.png  →  012.png",
                  "folder": "012_sword / a.png  →  012.png", "seq": "선택한 순서대로 1.png, 2.png …"}[r.mode]
            self.lbl_example.setText(f"예: {ex}")
        elif seq:
            nm = r.fmt(str(r.start)) + os.path.splitext(a.name)[1]
            self.lbl_example.setText(f"폴더 순서 → 파일 이름 순서로 번호를 매깁니다.   예: {nm}, …")
        else:
            nm = r.target_name(a, r.number_for(a))
            src = a.name if r.mode != 'folder' else f"{os.path.basename(a.folder.path)} / {a.name}"
            self.lbl_example.setText(f"예: {src}  →  {nm or '(제외)'}")
        self.view.viewport().update()
        self.update_status()
        self._refresh_preview_text()

    # ---------------------------------------------------------- 미리보기
    def on_current_changed(self, cur, prev):
        a = self.current_asset()
        if a is None or a is self.preview_asset:
            return
        self.preview_asset = a
        self._refresh_preview_text()
        self.preview_gen += 1
        gen = self.preview_gen
        dpr = self.devicePixelRatioF()
        box = int(1400 * dpr)

        def work():
            try:
                im, dims = load_rgba(a.path, (box, box))
                small = im.copy()
                small.thumbnail((48, 48))
                bg = Image.new('RGBA', small.size, (20, 24, 40, 255))
                bg.alpha_composite(small)
                bg = ImageEnhance.Color(bg.convert('RGB')).enhance(1.5).filter(ImageFilter.GaussianBlur(4))
                self.bus.previewReady.emit(gen, a, to_qimage(im), to_qimage(bg), dims)
            except Exception as e:
                self.bus.previewFailed.emit(gen, a, str(e))

        threading.Thread(target=work, daemon=True).start()
        self.on_rules_changed()

    def _on_preview(self, gen, a, img, bg, dims):
        if gen != self.preview_gen:
            return
        self.pv_dims[a.path] = dims
        self.preview.set_image(img, bg)
        self._refresh_preview_text()

    def _on_preview_fail(self, gen, a, msg):
        if gen == self.preview_gen:
            self.preview.set_message(f"미리보기를 열 수 없습니다\n{msg}")

    def _clear_preview(self):
        self.preview_asset = None
        self.preview.set_message("이미지를 고르면 크게 보여 줍니다")
        self.lbl_pv_name.setText("")
        self.lbl_pv_meta.setText("")
        self.lbl_result.setText("")
        self.lbl_result.hide()

    def _set_pill(self, text, kind):
        self.lbl_result.setText(text)
        self.lbl_result.setObjectName({'on': 'pill', 'warn': 'pillWarn'}.get(kind, 'pillMute'))
        self.lbl_result.style().unpolish(self.lbl_result)
        self.lbl_result.style().polish(self.lbl_result)
        self.lbl_result.show()

    def _refresh_preview_text(self):
        a = self.preview_asset
        if not a:
            return
        self.lbl_pv_name.setText(a.name)
        meta = [a.folder.display]
        dims = self.pv_dims.get(a.path)
        if dims:
            meta.append(f"{dims[0]} × {dims[1]}")
        meta += [human_size(a.size), datetime.fromtimestamp(a.mtime).strftime('%Y-%m-%d %H:%M')]
        self.lbl_pv_meta.setText("   ·   ".join(meta))
        sel = self.is_selected(a)
        self.btn_pv_toggle.setText("선택 해제" if sel else "선택")
        r = self._rules_cache
        if r.mode == 'seq':
            b, _ = self.badge_for(a)
            if sel:
                self._set_pill(f"→  {b[1:]}{os.path.splitext(a.name)[1]}", 'on')
            else:
                self._set_pill("→  선택하면 번호가 매겨집니다", 'mute')
        else:
            nm = r.target_name(a, r.number_for(a))
            if nm:
                self._set_pill(f"→  {nm}", 'on' if sel else 'mute')
            else:
                self._set_pill("번호 없음 · 복사에서 제외", 'warn')

    # ---------------------------------------------------------- 되돌리기
    def _update_undo_button(self):
        self.btn_undo.setEnabled(os.path.exists(self.undo_path))

    def undo_last(self):
        try:
            with open(self.undo_path, encoding='utf-8-sig') as f:
                rec = json.load(f)
        except Exception:
            self.toast.show_msg("되돌릴 작업이 없습니다")
            self._update_undo_button()
            return
        n = len(rec.get('items', []))
        if not ask(self, "마지막 복사 되돌리기",
                   f"{rec.get('time', '')}에\n{rec.get('dest', '')}\n로 복사한 {n}개를 지울까요?\n\n"
                   "복사 뒤에 내용이 바뀐 파일은 지우지 않고 남겨 둡니다.\n덮어썼던 파일은 백업에서 되살립니다."):
            return
        removed, restored, kept = undo_batch(rec)
        try:
            os.remove(self.undo_path)
        except OSError:
            pass
        self._update_undo_button()
        msg = f"되돌렸습니다 · {removed}개 삭제"
        if restored:
            msg += f" · {restored}개 복원"
        if kept:
            msg += f" · {kept}개는 바뀌어서 남겨 둠"
        self.toast.show_msg(msg)

    # ---------------------------------------------------------- 복사
    def open_copy_dialog(self):
        if not self.selected:
            return
        if not self.source_dir:
            warn(self, "안내", "먼저 상위 폴더를 지정해 주세요.")
            return
        if self.dialog:
            self.dialog.raise_()
            return
        self.dialog = CopyDialog(self)
        self.dialog.finished.connect(lambda _: setattr(self, 'dialog', None))
        self.dialog.open()

    def _on_batch_done(self, res):
        if res['record']:
            rec = {'time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'dest': res['dest'], 'items': res['record']}
            try:
                with open(self.undo_path, 'w', encoding='utf-8') as f:
                    json.dump(rec, f, ensure_ascii=False, indent=1)
            except Exception:
                logging.exception("되돌리기 기록 저장 실패")
        logging.info("복사 완료: ok=%d skip=%d fail=%d dest=%s", res['ok'], res['skip'], res['fail'], res['dest'])
        self._update_undo_button()
        self.save_settings()
        if self.dialog:
            self.dialog.finish(res)
        if res['ok'] and not res['fail']:
            self.toast.show_msg(f"✓  {res['ok']}장을 복사했습니다")

    # ---------------------------------------------------------- 기타
    def show_context_menu(self, a, pos):
        m = QMenu(self)
        glass_popup(m)
        m.addAction("선택 해제" if self.is_selected(a) else "선택", lambda: self.toggle(a))
        m.addAction("기본 프로그램으로 열기", lambda: self.open_external(a))
        m.addAction("탐색기에서 위치 보기", lambda: self.reveal(a))
        if self.view_kind and self.view_kind[0] == 'sel':
            m.addSeparator()
            m.addAction("이 파일이 있는 폴더로 가기", lambda: self.goto_folder(a))
        m.exec(pos)

    def goto_folder(self, a):
        for attempt in range(2):
            for i in range(self.flist.count()):
                if self.flist.item(i).data(Qt.ItemDataRole.UserRole) == a.folder.idx:
                    self.flist.setCurrentRow(i)
                    self.flist.scrollToItem(self.flist.item(i))
                    row = self.model.rows.get(a.path)
                    if row is not None:
                        self.view.setCurrentIndex(self.model.index(row))
                    return
            self.ed_search.clear()
            self.sw_unsel.setChecked(False)
            self.refresh_folder_list()

    def open_external(self, a):
        if a:
            try:
                os.startfile(a.path)
            except Exception as e:
                error(self, "오류", str(e))

    def reveal(self, a):
        if a:
            subprocess.Popen(['explorer', '/select,', os.path.normpath(a.path)])

    def closeEvent(self, e):
        if self.dialog and self.dialog.running:
            info(self, "안내", "복사가 끝난 뒤에 닫아 주세요.")
            e.ignore()
            return
        self.save_settings()
        self.pool.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(e)


# ================================================================ 시작
def setup_app(argv):
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setStyle('Fusion')
    from PySide6.QtGui import QPalette
    pal = QPalette()
    for role, c in ((QPalette.ColorRole.Window, '#10162a'), (QPalette.ColorRole.Base, '#141a2e'),
                    (QPalette.ColorRole.AlternateBase, '#181f36'), (QPalette.ColorRole.Button, '#1c2338'),
                    (QPalette.ColorRole.Text, '#f2f4fa'), (QPalette.ColorRole.WindowText, '#f2f4fa'),
                    (QPalette.ColorRole.ButtonText, '#f2f4fa'), (QPalette.ColorRole.Highlight, '#0a84ff'),
                    (QPalette.ColorRole.HighlightedText, '#ffffff'), (QPalette.ColorRole.ToolTipBase, '#1c2238'),
                    (QPalette.ColorRole.ToolTipText, '#f2f4fa'), (QPalette.ColorRole.PlaceholderText, '#7d8396')):
        pal.setColor(role, QColor(c))
    app.setPalette(pal)
    app.setFont(ui_font(10))
    app.setStyleSheet(build_qss(make_arrow_images()))
    return app


def main():
    sdir = settings_dir()
    logging.basicConfig(filename=os.path.join(sdir, 'asset_organizer.log'), level=logging.INFO, encoding='utf-8',
                        format='%(asctime)s %(levelname)s %(message)s')

    def hook(exc, val, tb):
        logging.error("처리되지 않은 오류\n%s", ''.join(traceback.format_exception(exc, val, tb)))
        try:
            error(None, APP_NAME, f"예상하지 못한 문제가 생겼습니다.\n{val}\n\n자세한 내용은 로그 파일에 남겼습니다:\n"
                                  f"{os.path.join(sdir, 'asset_organizer.log')}")
        except Exception:
            pass

    sys.excepthook = hook
    app = setup_app(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
