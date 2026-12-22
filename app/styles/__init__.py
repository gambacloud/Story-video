"""Styles: how each moment is framed on screen. One renderer per style, all with the same signature as
render.render, chosen by storyboard.style. A new style is a new module plus one line here; nothing else
in the app changes. Continuous mode has its own renderer and ignores the style (a morph needs the full frame)."""
from __future__ import annotations

from ..render import render as render_plain
from .polaroid import render_polaroid

RENDERERS = {
    "plain": render_plain,
    "polaroid": render_polaroid,
}


def renderer(style: str):
    return RENDERERS.get(style, render_plain)
