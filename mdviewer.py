#!/usr/bin/env python3
"""Markdown Viewer: a small GTK 3 window that shows .md files.

The Markdown is turned into HTML by python-markdown and the HTML is drawn
into a plain GtkTextView with text tags, so there is no web engine and the
window takes its look (colors, fonts, frames) from the desktop's GTK theme.
"""
import os
import re
import sys
import html
from html.parser import HTMLParser
from urllib.parse import unquote, urlparse

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango  # noqa: E402

import markdown  # noqa: E402
from markdown.extensions import Extension  # noqa: E402
from markdown.inlinepatterns import SimpleTagInlineProcessor  # noqa: E402

APP_ID = "de.synthelicz.MdViewer"
APP_NAME = "Markdown Viewer"


class StrikeExtension(Extension):
    """~~text~~ as strikethrough, as on GitHub."""

    def extendMarkdown(self, md):
        md.inlinePatterns.register(SimpleTagInlineProcessor(r"(~~)(.+?)~~", "del"), "del", 175)


MD_EXTENSIONS = ("extra", "toc", "sane_lists", StrikeExtension())
FENCE_RE = re.compile(r"^(\s*)(```|~~~)")
ITEM_RE = re.compile(r"^( *)(?:[-*+]|\d+[.)])\s")


def github_lists(text):
    """Make GitHub-style lists readable for python-markdown.

    GitHub nests list items indented by 2 spaces and lets a list follow a
    paragraph without a blank line; python-markdown wants 4 spaces and the
    blank line. Code in fences is left as it is.
    """
    lines = text.split("\n")
    indents, in_fence = [], False
    for line in lines:
        if FENCE_RE.match(line):
            in_fence = not in_fence
        elif not in_fence:
            m = ITEM_RE.match(line)
            if m and m.group(1):
                indents.append(len(m.group(1)))
    factor = 4 / min(indents) if indents and min(indents) < 4 else 1

    out, fence_shift, prev = [], None, ""
    for line in lines:
        f = FENCE_RE.match(line)
        if fence_shift is not None:                 # inside a fence
            if f:
                fence_shift_now, fence_shift = fence_shift, None
                out.append(" " * fence_shift_now + line)
            else:
                out.append(" " * fence_shift + line)
            prev = line
            continue
        lead = len(line) - len(line.lstrip(" "))
        new_lead = round(lead * factor) if lead and line.strip() else lead
        if f:
            fence_shift = new_lead - lead
        is_item = ITEM_RE.match(line)
        if (is_item and not lead and prev.strip() and not ITEM_RE.match(prev)
                and not prev.startswith((" ", "\t", ">", "#", "|"))):
            out.append("")                          # list right after a paragraph
        out.append(" " * new_lead + line[lead:])
        prev = line
    return "\n".join(out)
MD_SUFFIXES = (".md", ".markdown", ".mdown", ".mkd", ".mkdn", ".txt")
INDENT_PX = 28
HEADING_SCALE = {"h1": 1.9, "h2": 1.55, "h3": 1.3, "h4": 1.12, "h5": 1.0, "h6": 0.9}
BLOCK_TAGS = {"p", "div", "dl", "table", "pre", "blockquote", "ul", "ol", "hr",
              "h1", "h2", "h3", "h4", "h5", "h6"}
SKIP_TAGS = {"script", "style", "head", "title"}


def picture_path(src, base_dir):
    """The local file an image source points to, or None (web pictures are not loaded)."""
    if not src:
        return None
    u = urlparse(src)
    if u.scheme == "file":
        path = unquote(u.path)
    elif u.scheme:
        return None
    else:
        path = os.path.join(base_dir, unquote(u.path))
    path = os.path.normpath(os.path.expanduser(path))
    return path if os.path.isfile(path) else None


def _size_attr(value):
    """The number in a width/height attribute ("220", "220px"); None for "50%" or junk."""
    m = re.fullmatch(r"\s*(\d+)(?:px)?\s*", value or "")
    return int(m.group(1)) if m and int(m.group(1)) > 0 else None


def load_picture(path, width=None, height=None, max_width=800):
    """Load a picture at the size the document asks for, never wider than max_width."""
    try:
        fmt, w0, h0 = GdkPixbuf.Pixbuf.get_file_info(path)
        if fmt is None or not w0 or not h0:
            return None
        w, h = _size_attr(width), _size_attr(height)
        if w and not h:
            h = round(h0 * w / w0)
        elif h and not w:
            w = round(w0 * h / h0)
        elif not w:
            w, h = w0, h0
        if w > max_width:
            w, h = max_width, round(h * max_width / w)
        if (w, h) == (w0, h0):
            return GdkPixbuf.Pixbuf.new_from_file(path)
        return GdkPixbuf.Pixbuf.new_from_file_at_scale(path, max(1, w), max(1, h), False)
    except GLib.Error:
        return None


class TableCell(Gtk.Bin):
    """A table cell whose width can be set; its text wraps to fit."""

    def __init__(self, child):
        super().__init__()
        self.width = None
        self.add(child)

    def set_width(self, width):
        self.width = width
        self.queue_resize()

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_get_preferred_width(self):
        low, natural = self.get_child().get_preferred_width()
        if self.width is None:
            # Not squeezed below its own width: a wide table scrolls instead.
            return natural, natural
        width = max(low, self.width)
        return width, width

    def do_get_preferred_height(self):
        return self.get_child().get_preferred_height()

    def do_get_preferred_height_for_width(self, width):
        return self.get_child().get_preferred_height_for_width(width)

    def do_get_preferred_width_for_height(self, _height):
        return self.do_get_preferred_width()

    def do_size_allocate(self, allocation):
        self.set_allocation(allocation)
        self.get_child().size_allocate(allocation)


# --------------------------------------------------------------------------
# HTML -> GtkTextBuffer
# --------------------------------------------------------------------------
class BufferWriter(HTMLParser):
    """Writes the HTML that python-markdown makes into a GtkTextBuffer."""

    def __init__(self, view, base_dir, max_image_width):
        super().__init__(convert_charrefs=True)
        self.view = view
        self.buf = view.buffer
        self.base_dir = base_dir
        self.max_image_width = max_image_width
        self.tags = []            # stack of (html tag, [GtkTextTag]) currently open
        self.lists = []           # stack of [kind, next number]
        self.quote_depth = 0
        self.dd_depth = 0
        self.skip = 0
        self.pre = None           # collected text of an open <pre>
        self.table = None         # rows of the open <table>
        self.newlines = 2         # newlines at the end of the buffer (2 = at top)
        self.last = "\n"
        self.after_bullet = False

    # ---- writing --------------------------------------------------------
    def _end(self):
        return self.buf.get_end_iter()

    def _active_tags(self):
        out = []
        for _, tags in self.tags:
            out.extend(tags)
        depth = len(self.lists) + self.quote_depth + self.dd_depth
        if depth:
            out.append(self.view.indent_tag(depth))
        if self.quote_depth:
            out.append(self.view.tag("quote"))
        return out

    def write(self, text, extra=()):
        if not text:
            return
        self.buf.insert_with_tags(self._end(), text, *self._active_tags(), *extra)
        stripped = text.rstrip("\n")
        if stripped:
            self.newlines = len(text) - len(stripped)
        else:
            self.newlines += len(text)
        self.last = text[-1]
        self.after_bullet = False

    def block(self, n=2):
        """Start a new block: make sure the buffer ends in n newlines."""
        if self.buf.get_char_count() == 0:
            return
        if self.lists and n > 1:
            n = 1
        if self.newlines < n:
            self.buf.insert(self._end(), "\n" * (n - self.newlines))
            self.newlines = n
            self.last = "\n"

    def push(self, html_tag, *tag_names_or_tags):
        tags = [self.view.tag(t) if isinstance(t, str) else t for t in tag_names_or_tags]
        self.tags.append((html_tag, tags))

    def pop(self, html_tag):
        for i in range(len(self.tags) - 1, -1, -1):
            if self.tags[i][0] == html_tag:
                del self.tags[i]
                return

    # ---- parser callbacks ----------------------------------------------
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if self.skip:
            return
        if "id" in a and self.table is None and self.pre is None:
            self.view.anchors[a["id"]] = self.buf.create_mark(None, self._end(), True)

        if self.table is not None:
            self._table_start(tag, a)
            return
        if self.pre is not None:
            return

        if tag in BLOCK_TAGS and not (tag == "p" and self.after_bullet):
            self.block(1 if tag in ("ul", "ol") and self.lists else 2)

        if tag in HEADING_SCALE:
            self.push(tag, tag)
        elif tag in ("strong", "b", "dt"):
            self.push(tag, "bold")
        elif tag in ("em", "i", "cite"):
            self.push(tag, "italic")
        elif tag in ("del", "s", "strike"):
            self.push(tag, "strike")
        elif tag in ("u", "ins"):
            self.push(tag, "underline")
        elif tag == "mark":
            self.push(tag, "mark")
        elif tag in ("code", "kbd", "samp", "tt"):
            self.push(tag, "code")
        elif tag == "sup":
            self.push(tag, "sup")
        elif tag == "sub":
            self.push(tag, "sub")
        elif tag == "a":
            href = a.get("href")
            self.push(tag, self.view.link_tag(href) if href else "bold")
        elif tag == "pre":
            self.pre = []
        elif tag == "blockquote":
            self.quote_depth += 1
        elif tag == "dd":
            self.block(1)
            self.dd_depth += 1
        elif tag in ("ul", "ol"):
            start = int(a.get("start", "1")) if a.get("start", "1").isdigit() else 1
            self.lists.append([tag, start])
        elif tag == "li":
            self.block(1)
            if self.lists:
                kind = self.lists[-1]
                if kind[0] == "ol":
                    bullet = f"{kind[1]}. "
                    kind[1] += 1
                else:
                    bullet = ("•", "◦", "▪")[(len(self.lists) - 1) % 3] + " "
                self.write(bullet, (self.view.tag("bullet"),))
                self.after_bullet = True
        elif tag == "br":
            self.write("\n")
        elif tag == "hr":
            self.view.add_rule(self._end())
            self.newlines = 0
            self.block(2)
        elif tag == "img":
            self._image(a)
        elif tag == "table":
            self.table = {"rows": []}
        elif tag == "input" and a.get("type") == "checkbox":
            self.write("☑ " if "checked" in a else "☐ ")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if self.table is not None:
            self._table_endtag(tag)
            return
        if tag == "pre" and self.pre is not None:
            text = "".join(self.pre).rstrip("\n")
            self.pre = None
            self.write(text, (self.view.tag("pre"),))
            self.block(2)
            return
        if self.pre is not None:
            return

        if tag == "blockquote":
            self.quote_depth = max(0, self.quote_depth - 1)
        elif tag == "dd":
            self.dd_depth = max(0, self.dd_depth - 1)
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
        else:
            self.pop(tag)
        if tag in BLOCK_TAGS:
            self.block(2)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_data(self, data):
        if self.skip:
            return
        if self.pre is not None:
            self.pre.append(data)
            return
        if self.table is not None:
            self._table_data(data)
            return
        text = re.sub(r"\s+", " ", data)
        if self.last in "\n  ":
            text = text.lstrip(" ")
        if self.after_bullet:
            m = re.match(r"\[([ xX])\] ", text)
            if m:
                text = ("☑ " if m.group(1) != " " else "☐ ") + text[4:]
        self.write(text)

    # ---- images ---------------------------------------------------------
    def _picture(self, a):
        """The picture of an <img> as a pixbuf, or None if it cannot be shown."""
        path = picture_path(a.get("src", ""), self.base_dir)
        return load_picture(path, a.get("width"), a.get("height"), self.max_image_width) if path else None

    def _image(self, a):
        pixbuf = self._picture(a)
        if pixbuf is None:
            alt = a.get("alt") or os.path.basename(a.get("src", "")) or "picture"
            self.write(f"[picture: {alt}]", (self.view.tag("dim"),))
            return
        start = self.buf.create_mark(None, self._end(), True)
        self.buf.insert_pixbuf(self._end(), pixbuf)
        # A picture inside a link follows the link; any other opens in the image viewer.
        links = [t for _, tags in self.tags for t in tags if t in self.view.links]
        tag = links[-1] if links else self.view.link_tag(a.get("src", ""), underline=False)
        self.buf.apply_tag(tag, self.buf.get_iter_at_mark(start), self._end())
        self.buf.delete_mark(start)
        self.newlines = 0
        self.last = "x"
        self.after_bullet = False

    # ---- tables ---------------------------------------------------------
    # Table cells are collected as Pango markup and shown as a GtkGrid.
    CELL_MARKUP = {"strong": "b", "b": "b", "em": "i", "i": "i", "code": "tt",
                   "kbd": "tt", "del": "s", "s": "s", "sup": "sup", "sub": "sub"}

    def _table_start(self, tag, a):
        t = self.table
        cell = t.get("cell")
        if tag == "tr":
            t["rows"].append([])
        elif tag in ("td", "th") and t["rows"]:
            style = a.get("style", "") + " " + a.get("align", "")
            align = "right" if "right" in style else "center" if "center" in style else "left"
            cell = {"markup": [], "head": tag == "th", "align": align, "open": []}
            t["rows"][-1].append(cell)
            t["cell"] = cell
        elif cell is not None:
            if tag in self.CELL_MARKUP:
                m = self.CELL_MARKUP[tag]
                cell["markup"].append(f"<{m}>")
                cell["open"].append((tag, f"</{m}>"))
            elif tag == "a" and a.get("href"):
                href = GLib.markup_escape_text(a["href"])
                cell["markup"].append(f'<a href="{href}">')
                cell["open"].append((tag, "</a>", a["href"]))
            elif tag == "br":
                cell["markup"].append("\n")
            elif tag == "img":
                links = [o[2] for o in cell["open"] if len(o) > 2]
                cell["markup"].append({
                    "pixbuf": self._picture(a),
                    "href": links[-1] if links else a.get("src", ""),
                    "alt": a.get("alt") or os.path.basename(a.get("src", "")) or "picture"})

    def _table_endtag(self, tag):
        t = self.table
        cell = t.get("cell")
        if tag == "table":
            self._table_end()
        elif tag in ("td", "th"):
            t["cell"] = None
        elif cell is not None:
            for i in range(len(cell["open"]) - 1, -1, -1):
                if cell["open"][i][0] == tag:
                    # Close everything opened after it too, so the markup stays valid.
                    for o in reversed(cell["open"][i:]):
                        cell["markup"].append(o[1])
                    del cell["open"][i:]
                    break

    def _table_data(self, data):
        cell = self.table.get("cell")
        if cell is not None:
            cell["markup"].append(GLib.markup_escape_text(re.sub(r"\s+", " ", data)))

    @staticmethod
    def _cell_parts(items):
        """Markup strings joined into runs of text, with the pictures between them."""
        parts, text = [], []
        for item in items:
            if isinstance(item, dict):
                if "".join(text).strip():
                    parts.append("".join(text).strip())
                text = []
                parts.append(item)
            else:
                text.append(item)
        if "".join(text).strip() or not parts:
            parts.append("".join(text).strip())
        return parts

    def _table_end(self):
        rows = [r for r in self.table["rows"] if r]
        self.table = None
        if not rows:
            return
        cells = [[(self._cell_parts(c["markup"]), c["head"], c["align"]) for c in r] for r in rows]
        self.block(2)
        self.view.add_table(self._end(), cells)
        self.newlines = 0
        self.last = "x"
        self.block(2)


# --------------------------------------------------------------------------
# The document view
# --------------------------------------------------------------------------
class MarkdownView(Gtk.TextView):
    def __init__(self, status_cb):
        super().__init__(editable=False, cursor_visible=False,
                         wrap_mode=Gtk.WrapMode.WORD_CHAR,
                         left_margin=24, right_margin=24,
                         top_margin=16, bottom_margin=24,
                         pixels_below_lines=2)
        self.buffer = self.get_buffer()
        self.status_cb = status_cb
        self.anchors = {}
        self.links = {}
        self.rules = []
        self.widgets = []
        self.tables = []
        self.selected_label = None
        self.on_link = None
        self._hover = None
        self._colors = {}
        self._make_tags()
        self.connect("style-updated", lambda *_: self._apply_colors())
        self.connect("motion-notify-event", self._on_motion)
        self.connect("button-release-event", self._on_click)
        self.connect("size-allocate", self._on_size)
        self.buffer.connect("mark-set", self._on_mark_set)

    # ---- tags -----------------------------------------------------------
    def _make_tags(self):
        b = self.buffer
        for h, scale in HEADING_SCALE.items():
            b.create_tag(h, weight=Pango.Weight.BOLD, scale=scale,
                         pixels_above_lines=int(10 * scale), pixels_below_lines=4)
        b.create_tag("bold", weight=Pango.Weight.BOLD)
        b.create_tag("italic", style=Pango.Style.ITALIC)
        b.create_tag("strike", strikethrough=True)
        b.create_tag("underline", underline=Pango.Underline.SINGLE)
        b.create_tag("mark")
        b.create_tag("sup", rise=6 * Pango.SCALE, scale=0.75)
        b.create_tag("sub", rise=-3 * Pango.SCALE, scale=0.75)
        b.create_tag("code", family="monospace")
        b.create_tag("pre", family="monospace", wrap_mode=Gtk.WrapMode.NONE,
                     left_margin=36, pixels_below_lines=0)
        b.create_tag("quote", style=Pango.Style.ITALIC)
        b.create_tag("bullet")
        b.create_tag("dim")
        b.create_tag("source", family="monospace", wrap_mode=Gtk.WrapMode.WORD_CHAR)
        b.create_tag("found")

    def tag(self, name):
        return self.buffer.get_tag_table().lookup(name)

    def indent_tag(self, depth):
        name = f"indent{depth}"
        t = self.tag(name)
        if t is None:
            t = self.buffer.create_tag(name, left_margin=24 + depth * INDENT_PX,
                                       indent=-INDENT_PX // 2)
        return t

    def link_tag(self, href, underline=True):
        t = self.buffer.create_tag(None, underline=Pango.Underline.SINGLE if underline
                                   else Pango.Underline.NONE)
        if self._colors.get("link"):
            t.set_property("foreground-rgba", self._colors["link"])
        self.links[t] = href
        return t

    def _apply_colors(self):
        ctx = self.get_style_context()
        fg = ctx.get_color(Gtk.StateFlags.NORMAL)

        def look(*names):
            for n in names:
                ok, c = ctx.lookup_color(n)
                if ok:
                    return c
            return None

        bg = look("theme_base_color", "base_color", "theme_bg_color") or Gdk.RGBA(1, 1, 1, 1)
        link = look("link_color", "theme_selected_bg_color", "selected_bg_color") or Gdk.RGBA(0.1, 0.3, 0.9, 1)
        sel = look("theme_selected_bg_color", "selected_bg_color") or link

        def mix(a, b, t):
            return Gdk.RGBA(a.red + (b.red - a.red) * t, a.green + (b.green - a.green) * t,
                            a.blue + (b.blue - a.blue) * t, 1)

        dark = (bg.red + bg.green + bg.blue) < 1.5
        # Links must stay readable on the page, whatever the theme picks.
        if dark and (link.red + link.green + link.blue) < 1.4:
            link = mix(link, Gdk.RGBA(1, 1, 1, 1), 0.45)
        self._colors = {"link": link}
        code_bg = mix(bg, fg, 0.10)
        self.tag("code").set_property("background-rgba", code_bg)
        self.tag("pre").set_property("paragraph-background-rgba", code_bg)
        self.tag("dim").set_property("foreground-rgba", mix(fg, bg, 0.45))
        self.tag("quote").set_property("foreground-rgba", mix(fg, bg, 0.30))
        self.tag("bullet").set_property("foreground-rgba", mix(fg, bg, 0.25))
        self.tag("mark").set_property("background-rgba", mix(bg, Gdk.RGBA(1, 0.85, 0, 1), 0.55))
        self.tag("found").set_property("background-rgba", sel)
        self.tag("found").set_property("foreground-rgba", look("theme_selected_fg_color") or bg)
        for t in self.links:
            t.set_property("foreground-rgba", link)

    # ---- content --------------------------------------------------------
    def clear(self):
        self.buffer.set_text("")
        tt = self.buffer.get_tag_table()
        for t in self.links:
            tt.remove(t)
        self.links.clear()
        self.anchors.clear()
        for w in self.widgets:
            w.destroy()
        self.widgets.clear()
        self.rules.clear()
        self.tables.clear()
        self.selected_label = None

    def show_markdown(self, text, base_dir):
        self.clear()
        page = markdown.markdown(github_lists(text), extensions=MD_EXTENSIONS,
                                 output_format="html")
        width = max(200, self.get_allocated_width() - 80) if self.get_realized() else 800
        writer = BufferWriter(self, base_dir, width)
        writer.feed(page)
        writer.close()
        # Drop the blank lines the last block left behind.
        end = self.buffer.get_end_iter()
        start = end.copy()
        while start.backward_char() and start.get_char() == "\n":
            pass
        if not start.is_end():
            start.forward_char()
            self.buffer.delete(start, end)
        self.buffer.place_cursor(self.buffer.get_start_iter())
        self.refit()

    def show_source(self, text):
        self.clear()
        self.buffer.insert_with_tags(self.buffer.get_end_iter(), text, self.tag("source"))
        self.buffer.place_cursor(self.buffer.get_start_iter())

    def show_message(self, title, body):
        self.clear()
        end = self.buffer.get_end_iter
        self.buffer.insert_with_tags(end(), title + "\n", self.tag("h2"))
        self.buffer.insert_with_tags(end(), body, self.tag("dim"))

    def add_rule(self, it):
        anchor = self.buffer.create_child_anchor(it)
        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        sep.set_margin_top(6)
        sep.set_margin_bottom(6)
        sep.set_size_request(self._rule_width(), -1)
        sep.show()
        self.add_child_at_anchor(sep, anchor)
        self.rules.append(sep)
        self.widgets.append(sep)

    def add_table(self, it, cells):
        anchor = self.buffer.create_child_anchor(it)
        ncol = max(len(r) for r in cells)
        grid = Gtk.Grid()
        columns = [[] for _ in range(ncol)]
        row = 0
        for n, r in enumerate(cells):
            for c in range(ncol):
                parts, head, align = r[c] if c < len(r) else ([""], False, "left")
                cell = TableCell(self._table_cell(parts, head, align))
                columns[c].append(cell)
                grid.attach(cell, c * 2, row, 1, 1)
            row += 1
            if head and n + 1 < len(cells) and not cells[n + 1][0][1]:
                grid.attach(Gtk.Separator(), 0, row, ncol * 2 - 1, 1)
                row += 1
        frame = Gtk.Frame(shadow_type=Gtk.ShadowType.IN)
        frame.add(grid)
        # Tables wider than the page scroll sideways on their own.
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                      vscrollbar_policy=Gtk.PolicyType.NEVER,
                                      propagate_natural_height=True)
        for c in range(1, ncol):
            grid.attach(self._column_handle(columns[c - 1], scroller), c * 2 - 1, 0, 1, row)
        scroller.connect("scroll-event", self._table_scroll)
        # Clicks and drags in a table stay there: the page behind it would
        # otherwise start a selection of its own and jump to it.
        for signal in ("button-press-event", "button-release-event", "motion-notify-event"):
            scroller.connect_after(signal, lambda *_: True)
        scroller.add(frame)
        scroller.show_all()
        self._fit_table(scroller, self._rule_width())
        self.add_child_at_anchor(scroller, anchor)
        self.widgets.append(scroller)
        self.tables.append(scroller)

    def _column_handle(self, column, scroller):
        """The line between two columns: drag it to size the column on its left,
        double-click it to give the column its own width back."""
        handle = Gtk.EventBox()
        handle.add(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, margin_start=3, margin_end=3))
        handle.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                          | Gdk.EventMask.BUTTON1_MOTION_MASK)
        handle.set_tooltip_text("Drag to change the width of the column, double-click to reset it")
        handle.connect("realize", lambda w: w.get_window().set_cursor(
            Gdk.Cursor.new_from_name(w.get_display(), "col-resize")))
        drag = {}

        def set_width(width):
            for cell in column:
                cell.set_width(width)
            self._fit_table(scroller, self._rule_width())

        def press(_w, ev):
            if ev.button == 1 and ev.type == Gdk.EventType._2BUTTON_PRESS:
                drag.clear()
                set_width(None)
            elif ev.button == 1:
                drag.update(x=ev.x_root, width=column[0].get_allocated_width())
            return True

        def motion(_w, ev):
            if drag:
                set_width(max(30, round(drag["width"] + ev.x_root - drag["x"])))
            return True

        def release(_w, _ev):
            drag.clear()
            return True

        handle.connect("button-press-event", press)
        handle.connect("motion-notify-event", motion)
        handle.connect("button-release-event", release)
        return handle

    def _table_cell(self, parts, head, align):
        xalign = {"left": 0, "center": 0.5, "right": 1}[align]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                      margin_start=7, margin_end=7, margin_top=4, margin_bottom=4)
        for part in parts:
            if isinstance(part, dict):
                box.pack_start(self._table_picture(part, xalign), False, False, 0)
                continue
            plain = re.sub(r"<[^>]+>", "", part)
            label = Gtk.Label(xalign=xalign, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                              max_width_chars=50, selectable=True)
            markup = f"<b>{part}</b>" if head else part
            try:
                label.set_markup(markup)
            except GLib.Error:
                label.set_text(html.unescape(plain))
            label.connect("activate-link", self._on_label_link)
            label.connect("notify::selection-bound", self._on_label_selection)
            box.pack_start(label, False, False, 0)
        return box

    # One selection at a time: in the page or in one table cell.
    def _on_label_selection(self, label, _prop):
        if not label.get_selection_bounds()[0]:
            return
        if self.selected_label not in (None, label):
            self.selected_label.select_region(0, 0)
        self.selected_label = label
        if self.buffer.get_has_selection():
            it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
            self.buffer.select_range(it, it)

    def _on_mark_set(self, buf, _it, mark):
        if mark is buf.get_insert() and buf.get_has_selection() and self.selected_label:
            self.selected_label.select_region(0, 0)
            self.selected_label = None

    def _table_picture(self, part, xalign):
        if part["pixbuf"] is None:
            label = Gtk.Label(label=f"[picture: {part['alt']}]", xalign=xalign)
            label.get_style_context().add_class("dim-label")
            return label
        events = Gtk.EventBox(halign=Gtk.Align.START if xalign == 0 else
                              Gtk.Align.END if xalign == 1 else Gtk.Align.CENTER)
        events.add(Gtk.Image.new_from_pixbuf(part["pixbuf"]))
        events.set_tooltip_text(part["href"])
        events.connect("realize", lambda w: w.get_window().set_cursor(
            Gdk.Cursor.new_from_name(w.get_display(), "pointer")))
        events.connect("button-release-event",
                       lambda _w, ev: ev.button == 1 and self._on_label_link(None, part["href"]))
        return events

    def _table_scroll(self, _scroller, ev):
        """Over a table, up/down scrolls the page and Ctrl zooms; sideways scrolls the table."""
        if ev.state & Gdk.ModifierType.CONTROL_MASK:
            self.emit("scroll-event", ev.copy())
            return True
        ok, dx, dy = ev.get_scroll_deltas()
        if ev.state & Gdk.ModifierType.SHIFT_MASK or ev.direction in (
                Gdk.ScrollDirection.LEFT, Gdk.ScrollDirection.RIGHT) or (ok and abs(dx) > abs(dy)):
            return False
        adj = self.get_vadjustment()
        step = adj.get_page_size() ** (2 / 3)      # the step GtkScrolledWindow uses
        if ev.direction == Gdk.ScrollDirection.UP:
            delta = -step
        elif ev.direction == Gdk.ScrollDirection.DOWN:
            delta = step
        else:
            delta = dy * step
        adj.set_value(min(adj.get_upper() - adj.get_page_size(), max(0, adj.get_value() + delta)))
        return True

    def _on_label_link(self, _label, uri):
        if self.on_link:
            self.on_link(uri)
        return True

    def _rule_width(self):
        w = self.get_allocated_width() if self.get_realized() else 800
        return max(50, w - self.get_left_margin() - self.get_right_margin() - 8)

    def refit(self):
        """Size rules and tables again once fonts or the width have changed."""
        GLib.idle_add(lambda: self._on_size() and False)

    def _on_size(self, *_):
        w = self._rule_width()
        for r in self.rules:
            if r.get_size_request()[0] != w:
                r.set_size_request(w, -1)
        for t in self.tables:
            self._fit_table(t, w)

    @staticmethod
    def _fit_table(scroller, page_width):
        # A child of a text view gets its minimum width, so ask for the table's
        # own width, as far as the page allows. Measured each time, as the
        # font size (zoom) changes it.
        w = min(scroller.get_child().get_preferred_width()[1], page_width)
        if scroller.get_min_content_width() != w:
            scroller.set_min_content_width(w)

    # ---- links ----------------------------------------------------------
    def _link_at(self, wx, wy):
        x, y = self.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(wx), int(wy))
        ok, it = self.get_iter_at_location(x, y)
        if not ok:
            return None
        for t in it.get_tags():
            if t in self.links:
                return self.links[t]
        return None

    def _on_motion(self, _w, ev):
        href = self._link_at(ev.x, ev.y)
        if href != self._hover:
            self._hover = href
            win = self.get_window(Gtk.TextWindowType.TEXT)
            name = "pointer" if href else "text"
            win.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), name))
            self.status_cb(href)
        return False

    def _on_click(self, _w, ev):
        if ev.button != 1 or self.buffer.get_has_selection():
            return False
        href = self._link_at(ev.x, ev.y)
        if href and self.on_link:
            self.on_link(href)
            return True
        return False

    def scroll_to_anchor(self, name):
        mark = self.anchors.get(name)
        if mark:
            self.scroll_to_mark(mark, 0.0, True, 0.0, 0.0)
            return True
        return False


# --------------------------------------------------------------------------
# The window
# --------------------------------------------------------------------------
class ViewerWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(820, 900)
        self.set_icon_name("text-markdown") if Gtk.IconTheme.get_default().has_icon(
            "text-markdown") else self.set_icon_name("text-x-generic")
        self.path = None
        self.text = ""
        self.monitor = None
        self.history = []
        self.show_src = False
        self.font_size = self._default_font_size()
        self.zoom = 1.0
        self._reload_id = 0

        self.accel = Gtk.AccelGroup()
        self.add_accel_group(self.accel)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(box)
        box.pack_start(self._menubar(), False, False, 0)

        self.view = MarkdownView(self._show_hover)
        self.view.on_link = self.follow_link
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_shadow_type(Gtk.ShadowType.IN)
        self.scroller.add(self.view)
        self.view.connect("scroll-event", self._on_scroll)
        box.pack_start(self.scroller, True, True, 0)

        box.pack_start(self._findbar(), False, False, 0)

        self.status = Gtk.Statusbar()
        box.pack_start(self.status, False, False, 0)

        # The font size applies to the text and to widgets in it (tables), so
        # it goes on the screen with a class that only this window's view has.
        self.font_class = f"mdview{id(self)}"
        self.view.get_style_context().add_class(self.font_class)
        self.font_css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), self.font_css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.connect("destroy", lambda *_: Gtk.StyleContext.remove_provider_for_screen(
            Gdk.Screen.get_default(), self.font_css))
        self._apply_zoom()

        self.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        self.drag_dest_add_uri_targets()
        self.connect("drag-data-received", self._on_drop)

        self.view.show_message("No document open",
                               "Open a Markdown file with File → Open (Ctrl+O), "
                               "or drop one onto this window.")
        self._set_status("Ready")
        box.show_all()
        self.findbar.hide()

    # ---- UI construction ------------------------------------------------
    def _item(self, menu, label, cb, accel=None, check=None):
        if check is None:
            item = Gtk.MenuItem.new_with_mnemonic(label)
            item.connect("activate", lambda *_: cb())
        else:
            item = Gtk.CheckMenuItem.new_with_mnemonic(label)
            item.set_active(check)
            item.connect("toggled", lambda w: cb(w.get_active()))
        accels = [accel] if isinstance(accel, str) else accel or []
        for n, a in enumerate(accels):
            key, mods = Gtk.accelerator_parse(a)
            # Only the first shortcut is shown in the menu.
            flags = Gtk.AccelFlags.VISIBLE if n == 0 else Gtk.AccelFlags(0)
            item.add_accelerator("activate", self.accel, key, mods, flags)
        menu.append(item)
        return item

    def _menu(self, bar, label):
        top = Gtk.MenuItem.new_with_mnemonic(label)
        menu = Gtk.Menu()
        menu.set_accel_group(self.accel)
        top.set_submenu(menu)
        bar.append(top)
        return menu

    def _menubar(self):
        bar = Gtk.MenuBar()
        m = self._menu(bar, "_File")
        self._item(m, "_Open…", self.choose_file, "<Control>o")
        self._item(m, "_Reload", self.reload, ["F5", "<Control>r"])
        self.back_item = self._item(m, "_Back", self.go_back, "<Alt>Left")
        self.back_item.set_sensitive(False)
        m.append(Gtk.SeparatorMenuItem())
        self._item(m, "_Close", self.close, "<Control>w")
        self._item(m, "E_xit", lambda: self.get_application().quit(), "<Control>q")

        m = self._menu(bar, "_Edit")
        self._item(m, "_Copy", self.copy, "<Control>c")
        self._item(m, "Select _All", self.select_all, "<Control>a")
        m.append(Gtk.SeparatorMenuItem())
        self._item(m, "_Find…", self.show_find, "<Control>f")
        self._item(m, "Find _Next", lambda: self.find(True), "F3")
        self._item(m, "Find _Previous", lambda: self.find(False), "<Shift>F3")

        m = self._menu(bar, "_View")
        self._item(m, "Zoom _In", lambda: self.set_zoom(self.zoom * 1.1),
                   ["<Control>plus", "<Control>equal", "<Control>KP_Add"])
        self._item(m, "Zoom _Out", lambda: self.set_zoom(self.zoom / 1.1),
                   ["<Control>minus", "<Control>KP_Subtract"])
        self._item(m, "_Normal Size", lambda: self.set_zoom(1.0), "<Control>0")
        m.append(Gtk.SeparatorMenuItem())
        self.src_item = self._item(m, "Markdown _Source", self.set_source, "<Control>u", check=False)

        m = self._menu(bar, "_Help")
        self._item(m, "_About " + APP_NAME, self.about)
        return bar

    def _findbar(self):
        self.findbar = Gtk.Box(spacing=6)
        self.findbar.set_border_width(4)
        self.findbar.pack_start(Gtk.Label(label="Find:"), False, False, 0)
        self.find_entry = Gtk.Entry()
        self.find_entry.set_width_chars(28)
        self.find_entry.connect("activate", lambda *_: self.find(True))
        self.find_entry.connect("changed", lambda *_: self.find(True, restart=True))
        self.find_entry.connect("key-press-event", self._find_key)
        self.findbar.pack_start(self.find_entry, False, False, 0)
        for label, fwd in (("Find Next", True), ("Previous", False)):
            b = Gtk.Button(label=label)
            b.connect("clicked", lambda _b, f=fwd: self.find(f))
            self.findbar.pack_start(b, False, False, 0)
        self.find_label = Gtk.Label()
        self.findbar.pack_start(self.find_label, False, False, 6)
        close = Gtk.Button(label="Close")
        close.connect("clicked", lambda *_: self.hide_find())
        self.findbar.pack_end(close, False, False, 0)
        return self.findbar

    # ---- files ----------------------------------------------------------
    def choose_file(self):
        dlg = Gtk.FileChooserDialog(title="Open", parent=self, action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Open", Gtk.ResponseType.ACCEPT)
        dlg.set_default_response(Gtk.ResponseType.ACCEPT)
        f = Gtk.FileFilter()
        f.set_name("Markdown files")
        for s in MD_SUFFIXES:
            f.add_pattern("*" + s)
            f.add_pattern("*" + s.upper())
        f.add_mime_type("text/markdown")
        dlg.add_filter(f)
        a = Gtk.FileFilter()
        a.set_name("All files")
        a.add_pattern("*")
        dlg.add_filter(a)
        if self.path:
            dlg.set_current_folder(os.path.dirname(self.path))
        if dlg.run() == Gtk.ResponseType.ACCEPT:
            self.open_path(dlg.get_filename())
        dlg.destroy()

    def open_path(self, path, remember=True, anchor=None):
        path = os.path.abspath(path)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError as e:
            self._error(f"Cannot open {os.path.basename(path)}", e.strerror or str(e))
            return False
        if remember and self.path and self.path != path:
            self.history.append(self.path)
        self.back_item.set_sensitive(bool(self.history))
        self.path = path
        self.text = text
        self.set_title(f"{os.path.basename(path)} - {APP_NAME}")
        self._watch()
        self._render()
        self.scroller.get_vadjustment().set_value(0)
        if anchor:
            GLib.idle_add(self.view.scroll_to_anchor, anchor)
        Gtk.RecentManager.get_default().add_item(Gio.File.new_for_path(path).get_uri())
        return True

    def reload(self, keep_scroll=True):
        if not self.path:
            return
        adj = self.scroller.get_vadjustment()
        pos = adj.get_value()
        try:
            with open(self.path, encoding="utf-8", errors="replace") as fh:
                self.text = fh.read()
        except OSError:
            self._set_status("The file is gone: " + self.path)
            return
        self._render()
        if keep_scroll:
            # The new text is laid out in idle time; restore once it has a height.
            GLib.timeout_add(60, lambda: adj.set_value(min(pos, adj.get_upper() - adj.get_page_size())) and False)

    def _render(self):
        if self.show_src:
            self.view.show_source(self.text)
        else:
            self.view.show_markdown(self.text, os.path.dirname(self.path))
        words = len(self.text.split())
        self._set_status(f"{self.path}    {words:,} words    {self.text.count(chr(10)) + 1:,} lines")

    def _watch(self):
        if self.monitor:
            self.monitor.cancel()
        self.monitor = Gio.File.new_for_path(self.path).monitor_file(Gio.FileMonitorFlags.WATCH_MOVES, None)
        self.monitor.connect("changed", self._on_file_changed)

    def _on_file_changed(self, _m, _f, _o, event):
        if event in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.CREATED,
                     Gio.FileMonitorEvent.CHANGED, Gio.FileMonitorEvent.RENAMED,
                     Gio.FileMonitorEvent.MOVED_IN):
            # Editors write in several steps; reload once they are done.
            if self._reload_id:
                GLib.source_remove(self._reload_id)
            self._reload_id = GLib.timeout_add(150, self._delayed_reload)

    def _delayed_reload(self):
        self._reload_id = 0
        self.reload()
        return False

    def go_back(self):
        if self.history:
            self.open_path(self.history.pop(), remember=False)
            self.back_item.set_sensitive(bool(self.history))

    def follow_link(self, href):
        if href.startswith("#"):
            if not self.view.scroll_to_anchor(unquote(href[1:])):
                self._set_status("No such heading: " + href)
            return
        u = urlparse(href)
        if u.scheme in ("", "file"):
            base = os.path.dirname(self.path) if self.path else os.getcwd()
            target = os.path.normpath(os.path.join(base, unquote(u.path))) if u.path else self.path
            if target and target.lower().endswith(MD_SUFFIXES) and os.path.isfile(target):
                if target == self.path:
                    self.view.scroll_to_anchor(unquote(u.fragment)) if u.fragment else None
                else:
                    self.open_path(target, anchor=unquote(u.fragment) or None)
                return
            if target and os.path.exists(target):
                href = Gio.File.new_for_path(target).get_uri()
            else:
                self._set_status("Not found: " + (target or href))
                return
        try:
            Gtk.show_uri_on_window(self, href, Gdk.CURRENT_TIME)
        except GLib.Error as e:
            self._set_status(f"Cannot open {href}: {e.message}")

    def _on_drop(self, _w, _ctx, _x, _y, data, _info, _time):
        uris = data.get_uris()
        if uris:
            path = Gio.File.new_for_uri(uris[0]).get_path()
            if path:
                self.open_path(path)
            for extra in uris[1:]:
                p = Gio.File.new_for_uri(extra).get_path()
                if p:
                    self.get_application().open_in_new_window(p)

    # ---- edit / view ----------------------------------------------------
    def copy(self):
        focus = self.get_focus()
        label = self.view.selected_label
        if isinstance(focus, Gtk.Entry):
            focus.copy_clipboard()
        elif label is not None:
            ok, start, end = label.get_selection_bounds()
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(label.get_text()[start:end], -1)
        else:
            self.view.buffer.copy_clipboard(Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD))

    def select_all(self):
        focus = self.get_focus()
        if isinstance(focus, Gtk.Entry):
            focus.select_region(0, -1)
        else:
            b = self.view.buffer
            b.select_range(b.get_start_iter(), b.get_end_iter())

    def set_source(self, on):
        self.show_src = on
        if self.path:
            self.reload(keep_scroll=False)

    @staticmethod
    def _default_font_size():
        name = Gtk.Settings.get_default().get_property("gtk-font-name") or ""
        size = Pango.FontDescription.from_string(name).get_size() / Pango.SCALE
        return size if size > 0 else 10.0

    def set_zoom(self, z):
        self.zoom = min(4.0, max(0.4, z))
        self._apply_zoom()
        self._set_status(f"Zoom {round(self.zoom * 100)}%")

    def _apply_zoom(self):
        size = self.font_size * self.zoom * 1.1
        c = self.font_class
        self.font_css.load_from_data(
            f".{c}, .{c} label {{ font-size: {size:.1f}pt; }}".encode())
        self.view.refit()

    def _on_scroll(self, _w, ev):
        if ev.state & Gdk.ModifierType.CONTROL_MASK:
            ok, _dx, dy = ev.get_scroll_deltas()
            if ev.direction == Gdk.ScrollDirection.UP or (ok and dy < 0):
                self.set_zoom(self.zoom * 1.1)
            elif ev.direction == Gdk.ScrollDirection.DOWN or (ok and dy > 0):
                self.set_zoom(self.zoom / 1.1)
            return True
        return False

    # ---- find -----------------------------------------------------------
    def show_find(self):
        self.findbar.show()
        self.find_entry.grab_focus()
        self.find_entry.select_region(0, -1)

    def hide_find(self):
        b = self.view.buffer
        b.remove_tag(self.view.tag("found"), b.get_start_iter(), b.get_end_iter())
        self.findbar.hide()
        self.find_label.set_text("")
        self.view.grab_focus()

    def _find_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self.hide_find()
            return True
        if ev.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and ev.state & Gdk.ModifierType.SHIFT_MASK:
            self.find(False)
            return True
        return False

    def find(self, forward, restart=False):
        if not self.findbar.get_visible():
            self.show_find()
            return
        needle = self.find_entry.get_text()
        b = self.view.buffer
        found_tag = self.view.tag("found")
        b.remove_tag(found_tag, b.get_start_iter(), b.get_end_iter())
        if not needle:
            self.find_label.set_text("")
            return
        flags = Gtk.TextSearchFlags.CASE_INSENSITIVE
        ins = b.get_iter_at_mark(b.get_insert())
        sel = b.get_iter_at_mark(b.get_selection_bound())
        if restart:
            start = min(ins, sel, key=lambda i: i.get_offset())
        elif forward:
            start = max(ins, sel, key=lambda i: i.get_offset())
        else:
            start = min(ins, sel, key=lambda i: i.get_offset())
        res = (start.forward_search if forward else start.backward_search)(needle, flags, None)
        wrapped = False
        if not res:
            edge = b.get_start_iter() if forward else b.get_end_iter()
            res = (edge.forward_search if forward else edge.backward_search)(needle, flags, None)
            wrapped = True
        if not res:
            self.find_label.set_text("Not found")
            return
        m_start, m_end = res
        b.select_range(m_start, m_end)
        b.apply_tag(found_tag, m_start, m_end)
        self.view.scroll_to_iter(m_start, 0.1, False, 0, 0)
        self.find_label.set_text("Wrapped around" if wrapped else "")

    # ---- misc -----------------------------------------------------------
    def _set_status(self, text):
        self.status.pop(0)
        self.status.push(0, text)
        self._status_text = text

    def _show_hover(self, href):
        self.status.pop(1)
        if href:
            self.status.push(1, href)

    def _error(self, title, detail):
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.ERROR,
                              buttons=Gtk.ButtonsType.OK, text=title)
        d.format_secondary_text(detail)
        d.run()
        d.destroy()

    def about(self):
        d = Gtk.AboutDialog(transient_for=self, modal=True, program_name=APP_NAME,
                            version="1.0", logo_icon_name=self.get_icon_name(),
                            comments="A small Markdown viewer.\nBuilt with GTK 3, so it "
                                     "looks like the rest of your desktop.")
        d.run()
        d.destroy()


class ViewerApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)

    def do_activate(self):
        ViewerWindow(self).present()

    def do_open(self, files, _n, _hint):
        for f in files:
            path = f.get_path()
            if path:
                self.open_in_new_window(path)

    def open_in_new_window(self, path):
        win = ViewerWindow(self)
        win.present()
        win.open_path(path)


def main():
    GLib.set_prgname(APP_ID)
    GLib.set_application_name(APP_NAME)
    return ViewerApp().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
