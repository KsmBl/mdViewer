# mdViewer

A small, fast Markdown viewer for the Linux desktop, built with GTK 3.

![Markdown Viewer showing a document with lists, code and a table](docs/screenshot.png)

mdViewer draws Markdown with native GTK widgets instead of a web engine, so it
starts quickly, needs little memory (about 45 MB of its own) and looks like the
rest of your desktop: it takes its colors, fonts and frames from your GTK theme,
light or dark.

## Features

- **Markdown Extra**: headings, emphasis, strikethrough (`~~text~~`), lists and
  task lists, quotes, code blocks, tables, footnotes, definition lists and
  horizontal rules. Lists nested GitHub style (2 spaces) work as on GitHub.
- **Pictures**: local images (`![alt](path)` and HTML `<img>`) are shown in the
  text and in table cells, at the `width` / `height` the document asks for and
  never wider than the window. Click a picture to open it in your image viewer.
  Web pictures are not downloaded; their alt text is shown instead.
- **Tables** as real tables, with formatting, links and pictures in the cells.
  Drag the line between two columns to make a column wider or narrower (its
  text wraps), double-click the line to reset it. Text in cells can be selected
  and copied. Tables wider than the window scroll sideways.
- **Links**: web links open in your browser, links to other Markdown files open
  in the viewer (Alt+Left goes back) and `#heading` links jump in the page.
- **Live reload**: the page updates when the file changes on disk and keeps
  your place, handy next to an editor.
- **Find** in the page, **zoom**, and a view of the **Markdown source**.
- Open files from the menu, the command line or by dropping them on the window.

## Keyboard shortcuts

| Keys | Action |
|---|---|
| Ctrl+O | Open a file |
| F5 / Ctrl+R | Reload |
| Alt+Left | Back to the previous document |
| Ctrl+F, F3, Shift+F3 | Find, next match, previous match |
| Ctrl+Plus, Ctrl+Minus, Ctrl+0 | Zoom in, out, normal size (or Ctrl+scroll) |
| Ctrl+U | Show the Markdown source |
| Ctrl+W, Ctrl+Q | Close the window, quit |

## Requirements

- Python 3
- GTK 3 with PyGObject
- [Python-Markdown](https://python-markdown.github.io/)

On Arch Linux:

```sh
sudo pacman -S python-gobject gtk3 python-markdown
```

On Debian / Ubuntu:

```sh
sudo apt install python3-gi gir1.2-gtk-3.0 python3-markdown
```

## Install

```sh
./install.sh            # installs mdviewer to ~/.local and adds a menu entry
./install.sh --default  # the same, and makes it the default app for .md files
```

Or run it without installing:

```sh
./mdviewer.py README.md
```
