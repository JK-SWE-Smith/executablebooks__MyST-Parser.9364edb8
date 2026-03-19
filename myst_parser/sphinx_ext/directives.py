"""MyST specific directives"""

from __future__ import annotations

from copy import copy
from typing import cast

from docutils import nodes
from docutils.parsers.rst import directives
from sphinx.directives import SphinxDirective
from sphinx.util.docutils import SphinxRole

from myst_parser.mocking import MockState


def align(argument):
    return directives.choice(argument, ("left", "center", "right"))


def figwidth_value(argument):
    if argument.lower() == "image":
        return "image"
    else:
        return directives.length_or_percentage_or_unitless(argument, "px")


class SubstitutionReferenceRole(SphinxRole):
    """Implement substitution references as a role.

    Note, in ``docutils/parsers/rst/roles.py`` this is left unimplemented.
    """

    def run(self) -> tuple[list[nodes.Node], list[nodes.system_message]]:
        subref_node = nodes.substitution_reference(self.rawtext, self.text)
        self.set_source_info(subref_node, self.lineno)
        subref_node["refname"] = nodes.fully_normalize_name(self.text)
        return [subref_node], []


class FigureMarkdown(SphinxDirective):
    """Directive for creating a figure with Markdown compatible syntax.

    Example::

        :::{figure-md} target
        <img src="img/fun-fish.png" alt="fishy" class="bg-primary mb-1" width="200px">

        This is a caption in **Markdown**
        :::

    """
    required_arguments = 0
    optional_arguments = 1
    final_argument_whitespace = True
    has_content = True
    option_spec = {'width': figwidth_value, 'class': directives.
        class_option, 'align': align, 'name': directives.unchanged}

    def run(self) -> list[nodes.Node]:
        # Get the target if provided
        target = ''
        if self.arguments:
            target = self.arguments[0]

        # Parse content - first line should be the image tag, rest is caption
        if not self.content:
            return self.figure_error('Figure content is empty')

        # Extract image tag from first line
        img_tag = self.content[0].strip()

        # Extract caption from remaining content
        caption_text = '\n'.join(self.content[1:])

        # Create the figure node
        figure_node = nodes.figure()

        # Handle options
        if 'align' in self.options:
            figure_node['align'] = self.options['align']

        if 'width' in self.options:
            figure_node['width'] = self.options['width']

        # Handle name option for target
        if 'name' in self.options:
            target = self.options['name']

        # Add classes from option
        if 'class' in self.options:
            figure_node['classes'] = self.options['class']

        # Parse the img tag to extract attributes
        # We need to parse src, alt, width, and class from the img tag
        import re
        img_match = re.match(r'<img\s+(.*?)\s*/?>', img_tag)
        if not img_match:
            return self.figure_error('Invalid image tag')

        img_attrs = img_match.group(1)

        # Extract individual attributes
        src_match = re.search(r'src=["\'](.*?)["\']', img_attrs)
        alt_match = re.search(r'alt=["\'](.*?)["\']', img_attrs)
        width_match = re.search(r'width=["\'](.*?)["\']', img_attrs)
        class_match = re.search(r'class=["\'](.*?)["\']', img_attrs)

        # Create image node
        image_node = nodes.image()
        if src_match:
            image_node['uri'] = src_match.group(1)
        else:
            return self.figure_error('Image src attribute is required')

        if alt_match:
            image_node['alt'] = alt_match.group(1)

        # Width from img tag takes precedence over directive option
        if width_match:
            image_node['width'] = width_match.group(1)
        elif 'width' in self.options:
            image_node['width'] = self.options['width']

        # Classes from img tag
        if class_match:
            img_classes = class_match.group(1).split()
            if 'class' in self.options:
                image_node['classes'] = img_classes + self.options['class']
            else:
                image_node['classes'] = img_classes
        elif 'class' in self.options:
            image_node['classes'] = self.options['class']

        figure_node.append(image_node)

        # Add caption if present
        if caption_text:
            caption_node = nodes.caption()
            # Parse the caption as markdown-like text
            # Create a paragraph with the caption text
            caption_paragraph = nodes.paragraph()
            caption_paragraph.append(nodes.Text(caption_text))
            caption_node.append(caption_paragraph)
            figure_node.append(caption_node)

        # Add target/name if provided
        if target:
            target_node = nodes.target(ids=[nodes.make_id(target)])
            target_node['names'].append(nodes.fully_normalize_name(target))
            return [target_node, figure_node]

        return [figure_node]

    def figure_error(self, message):
        """A warning for reporting an invalid figure."""
        return [self.state_machine.reporter.warning(message, line=self.lineno)]
