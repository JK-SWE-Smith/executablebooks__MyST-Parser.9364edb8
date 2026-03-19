"""MyST Markdown parser for sphinx."""

from __future__ import annotations

from docutils import nodes
from docutils.parsers.rst import Parser as RstParser
from sphinx.parsers import Parser as SphinxParser
from sphinx.util import logging

from myst_parser.config.main import (
    MdParserConfig,
    TopmatterReadError,
    merge_file_level,
    read_topmatter,
)
from myst_parser.mdit_to_docutils.sphinx_ import SphinxRenderer
from myst_parser.mdit_to_docutils.transforms import (
    CollectFootnotes,
    ResolveAnchorIds,
    SortFootnotes,
)
from myst_parser.parsers.mdit import create_md_parser
from myst_parser.warnings_ import create_warning

SPHINX_LOGGER = logging.getLogger(__name__)


class MystParser(SphinxParser):
    """Sphinx parser for Markedly Structured Text (MyST)."""
    supported: tuple[str, ...] = ('md', 'markdown', 'myst')
    """Aliases this parser supports."""
    settings_spec = RstParser.settings_spec
    """Runtime settings specification.

    Defines runtime settings and associated command-line options, as used by
    `docutils.frontend.OptionParser`.  This is a concatenation of tuples of:

    - Option group title (string or `None` which implies no group, just a list
      of single options).

    - Description (string or `None`).

    - A sequence of option tuples
    """
    config_section = 'myst parser'
    config_section_dependencies = 'parsers',
    translate_section_name = None

    def get_transforms(self):
        """Return list of transforms to apply to the document."""
        return [
            CollectFootnotes,
            ResolveAnchorIds,
            SortFootnotes,
        ]

    def parse(self, inputstring: str, document: nodes.document) -> None:
        """Parse source text.

        :param inputstring: The source string to parse
        :param document: The root docutils node to add AST elements to

        """
        config = document.settings
        try:
            topmatter = read_topmatter(inputstring)
        except TopmatterReadError as err:
            warning = create_warning(
                config, err, node=document, location=None
            )
            warning(err.message)
            topmatter = {}
        else:
            # we do not want to include the topmatter in the rendering
            inputstring = topmatter.pop("_content", inputstring)

        # merge the file-level config into the sphinx config
        config = merge_file_level(config, topmatter)

        # create the MD parser
        parser = create_md_parser(config, SphinxRenderer)

        # parse the document
        parser.parse(inputstring, document)
