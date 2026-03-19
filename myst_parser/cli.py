import argparse
import sys

from markdown_it.renderer import RendererHTML
from markdown_it.rules_core import StateCore
from mdit_py_plugins.anchors import anchors_plugin

from myst_parser.config.main import MdParserConfig
from myst_parser.parsers.mdit import create_md_parser


def print_anchors(args=None):
    """Print anchors from markdown text."""
    parser = argparse.ArgumentParser(description='Print anchors from markdown text')
    parser.add_argument('file', nargs='?', help='Markdown file to process')
    parser.add_argument('--text', '-t', help='Markdown text to process')
    parsed_args = parser.parse_args(args)

    # Create the parser with anchors plugin
    md = create_md_parser(MdParserConfig(), RendererHTML)
    md.use(anchors_plugin)

    # Get input text
    if parsed_args.text:
        text = parsed_args.text
    elif parsed_args.file:
        with open(parsed_args.file) as f:
            text = f.read()
    else:
        text = ""

    # Render and print
    result = md.render(text)
    print(result)
