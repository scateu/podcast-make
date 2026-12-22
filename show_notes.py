"""Render plain or legacy HTML show notes without trusting their markup."""

import re
from html import escape, unescape
from html.parser import HTMLParser
from urllib.parse import urlsplit


TAGS = frozenset({"p", "br", "blockquote", "a", "ul", "ol", "li", "strong", "em", "b", "i", "pre", "code"})
MARKUP = re.compile(r"<(?:" + "|".join(sorted(TAGS)) + r")(?=[\s/>])", re.IGNORECASE)
ENTITY = re.compile(r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]+);")
HIDDEN = {"script", "style", "iframe", "object", "template"}


def web_url(value):
    value = value.strip()
    if re.search(r"[\x00-\x20\x7f\s<>\"\\]", value):
        return ""
    try:
        url = urlsplit(value)
        return value if url.scheme in ("http", "https") and url.hostname and url.username is None else ""
    except ValueError:
        return ""


class NotesParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.output = []
        self.stack = []
        self.hidden = None

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            return
        if tag in HIDDEN:
            self.hidden = tag
        elif tag == "br":
            self.output.append("<br>")
        elif tag in TAGS:
            if tag == "a":
                self.handle_endtag("a")  # Don't nest links, even if the source does.
            href = next((value for key, value in attrs if key == "href"), None) if tag == "a" else None
            self.stack.append((tag, len(self.output), href))
            self.output.append("" if tag == "a" else f"<{tag}>")

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden:
                self.hidden = None
        elif any(name == tag for name, _, _ in self.stack):
            while self.close_tag() != tag:
                pass

    def handle_data(self, data):
        if not self.hidden:
            self.output.append(escape(data))

    def close_tag(self):
        tag, start, href = self.stack.pop()
        if tag == "a":
            # Legacy <a>URL</a> had no href; make it a link if the label is an HTTP(S) URL.
            target = href or unescape("".join(self.output[start + 1:]))
            if safe := web_url(target):
                self.output[start] = f'<a href="{escape(safe)}">'
                self.output.append("</a>")
        else:
            self.output.append(f"</{tag}>")
        return tag

    def render(self):
        self.close()
        while self.stack:
            self.close_tag()
        return "".join(self.output)


def render_notes(text):
    if not MARKUP.search(text):
        # Some archived descriptions are HTML stored as escaped text inside CDATA.
        text = ENTITY.sub(lambda entity: unescape(entity[0]), text)
        if not MARKUP.search(text):
            return f"<p>{escape(text)}</p>"
    parser = NotesParser()
    parser.feed(text)
    return f'<div class="episode-notes">{parser.render()}</div>'
