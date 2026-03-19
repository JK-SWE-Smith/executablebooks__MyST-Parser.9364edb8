"""This module holds the ``create_md_parser`` function,
which creates a parser from the config.
"""

from __future__ import annotations

from collections.abc import Callable

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererProtocol
from mdit_py_plugins.amsmath import amsmath_plugin
from mdit_py_plugins.attrs import attrs_block_plugin, attrs_plugin
from mdit_py_plugins.colon_fence import colon_fence_plugin
from mdit_py_plugins.deflist import deflist_plugin
from mdit_py_plugins.dollarmath import dollarmath_plugin
from mdit_py_plugins.field_list import fieldlist_plugin
from mdit_py_plugins.footnote import footnote_plugin
from mdit_py_plugins.front_matter import front_matter_plugin
from mdit_py_plugins.myst_blocks import myst_block_plugin
from mdit_py_plugins.myst_role import myst_role_plugin
from mdit_py_plugins.substitution import substitution_plugin
from mdit_py_plugins.tasklists import tasklists_plugin
from mdit_py_plugins.wordcount import wordcount_plugin

from myst_parser.config.main import MdParserConfig


def create_md_parser(config: MdParserConfig, renderer: Callable[[MarkdownIt
    ], RendererProtocol]) ->MarkdownIt:
    """Return a Markdown parser with the required MyST configuration."""
    # Create a new MarkdownIt instance
    md = MarkdownIt("commonmark", {"renderer": renderer})
    
    # Enable attributes plugin (both inline and block)
    md.use(attrs_plugin)
    md.use(attrs_block_plugin)
    
    # Enable colon fence plugin
    md.use(colon_fence_plugin)
    
    # Enable definition list
    md.use(deflist_plugin)
    
    # Enable dollar math (for $...$ and $$...$$)
    md.use(dollarmath_plugin)
    
    # Enable amsmath (for aligned equations)
    md.use(amsmath_plugin)
    
    # Enable field list
    md.use(fieldlist_plugin)
    
    # Enable footnotes
    md.use(footnote_plugin)
    
    # Enable front matter (YAML)
    md.use(front_matter_plugin)
    
    # Enable MyST blocks
    md.use(myst_block_plugin)
    
    # Enable MyST roles
    md.use(myst_role_plugin)
    
    # Enable substitution
    md.use(substitution_plugin)
    
    # Enable task lists
    md.use(tasklists_plugin)
    
    # Enable word count
    md.use(wordcount_plugin)
    
    return md
