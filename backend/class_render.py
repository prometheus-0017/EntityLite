"""
Class-based Entity Renderer (no instance concept).

In this program there is NO "instance" concept: an OOP-style instance is
expressed as a *derivation* of a class. For example:

    class Person:
        name: str
        age: int

    class Alice(Person):        # <- this derivation IS the entity
        name = 'Alice'
        age = 30

Given a specified class and a set of (folder, template) pairs, every entity
(i.e. every class derived from the specified class) is rendered once into
each folder using that folder's template.

Use case: programs written in different languages may share the same
entities; this unifies entity construction across languages.
"""

import os
import sys
from typing import List, Tuple
from jinja2 import Environment
from parser import (
    parse_source,
    get_all_ancestors,
    get_inherited_fields,
    is_leaf_class,
    ClassDef,
    FieldDef,
    _parse_value,
)


class RenderError(Exception):
    """Rendering error."""
    pass


class ClassEntityRenderer:
    """Renders class-derivation entities using templates."""

    def __init__(self):
        self.classes: dict[str, ClassDef] = {}
        self.dag: dict[str, list[str]] = {}

    def load_folder(self, folder_path: str):
        """Load all .ent files from a folder (only class definitions are used)."""
        if not os.path.isdir(folder_path):
            raise FileNotFoundError(f"Folder not found: {folder_path}")

        for filename in os.listdir(folder_path):
            if filename.endswith('.ent'):
                filepath = os.path.join(folder_path, filename)
                with open(filepath, 'r', encoding='utf-8') as f:
                    source = f.read()

                result = parse_source(source, source_file=filepath)

                # Merge classes (first definition wins)
                for name, cls in result.classes.items():
                    if name not in self.classes:
                        self.classes[name] = cls

        # Build DAG from merged classes
        self.dag = {
            name: [b for b in cls.bases if b in self.classes]
            for name, cls in self.classes.items()
        }

    def get_entities(self, class_name: str, leaf_only: bool = True) -> list[str]:
        """Get entity class names: all derivations of the specified class.

        Args:
            class_name: The root class whose derivations are entities
            leaf_only: If True, only leaf classes (no further derivation)
                       are treated as entities; intermediate abstract
                       classes are skipped.
        """
        if class_name not in self.classes:
            raise RenderError(f"Class '{class_name}' not found")

        entities = []
        for name in self.classes:
            if name == class_name:
                continue
            if class_name in get_all_ancestors(name, self.dag):
                if leaf_only and not is_leaf_class(name, self.dag):
                    continue
                entities.append(name)
        return entities

    def build_context(self, entity_name: str, root_class: str) -> dict:
        """Build the template rendering context for one entity class.

        Fields are merged along the inheritance chain: ancestor definitions
        first, then overridden by the entity's own assignments.
        """
        cls = self.classes[entity_name]

        merged: dict[str, FieldDef] = {}
        merged.update(get_inherited_fields(entity_name, self.classes, self.dag))
        merged.update(cls.fields)

        fields = {}
        types = {}
        for fname, fdef in merged.items():
            fields[fname] = _parse_value(fdef.value_repr) if fdef.has_value else None
            types[fname] = str(fdef.type_info) if fdef.type_info else "Any"

        # The direct base plays the role of "the class" in instance semantics:
        # class Alice(Person) <=> alice = Person(...)
        direct_base = next((b for b in cls.bases if b in self.classes), root_class)

        context = {
            'name': entity_name,
            'class_name': direct_base,
            'class': direct_base,  # backward compatibility with existing templates
            'root': root_class,
            'bases': cls.bases,
            'ancestors': get_all_ancestors(entity_name, self.dag),
            'fields': fields,
            'types': types,
        }
        # Expose fields directly for convenient access in templates
        context.update(fields)
        return context

    def render_pairs(
        self,
        class_name: str,
        folder_template_pairs: List[Tuple[str, str]],
        filename_pattern: str = "{name}.txt",
        leaf_only: bool = True,
    ):
        """Render all entities of a class into each (folder, template) pair.

        Args:
            class_name: The specified class; its derivations are the entities
            folder_template_pairs: List of (output_folder, template_path)
            filename_pattern: Output filename pattern ({name}, {class_name})
            leaf_only: Only render leaf derivations (default True)
        """
        entities = self.get_entities(class_name, leaf_only=leaf_only)
        if not entities:
            print(f"No entities (derivations) found for class '{class_name}'")
            return

        env = Environment()

        for output_folder, template_path in folder_template_pairs:
            if not os.path.isfile(template_path):
                raise RenderError(f"Template not found: {template_path}")

            with open(template_path, 'r', encoding='utf-8') as f:
                template = env.from_string(f.read())

            os.makedirs(output_folder, exist_ok=True)
            print(f"\nRendering to {output_folder} using {template_path}:")

            for entity_name in entities:
                context = self.build_context(entity_name, class_name)
                output = template.render(context)

                filename = filename_pattern.format(
                    name=entity_name,
                    class_name=context['class_name'],
                )
                filepath = os.path.join(output_folder, filename)
                with open(filepath, 'w', encoding='utf-8') as f:
                    f.write(output)

                print(f"Rendered: {filepath}")


def main():
    """CLI entry point for class-based entity renderer."""
    import argparse

    parser = argparse.ArgumentParser(
        description='Render class-derivation entities using templates '
                    '(no instance concept: instances are class derivations)',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Render all derivations of Person into two folders with different templates
  %(prog)s entities/ Person py_out/ python.tpl js_out/ javascript.tpl

  # Custom filename pattern
  %(prog)s entities/ Person out/ python.tpl --filename "{name}_entity.py"

  # Include intermediate (non-leaf) derivations as entities too
  %(prog)s entities/ Person out/ python.tpl --all
        """
    )

    parser.add_argument('source_folder', help='Folder containing .ent files')
    parser.add_argument('class_name', help='The specified class; its derivations are entities')
    parser.add_argument('pairs', nargs='+', help='Pairs of (output_folder, template_path)')
    parser.add_argument('--filename', default='{name}.txt',
                        help='Output filename pattern (supports {name}, {class_name})')
    parser.add_argument('--all', action='store_true',
                        help='Render all derivations, not only leaf classes')

    args = parser.parse_args()

    if len(args.pairs) % 2 != 0:
        parser.error("Pairs must be (output_folder, template_path) tuples")

    folder_template_pairs = [
        (args.pairs[i], args.pairs[i + 1])
        for i in range(0, len(args.pairs), 2)
    ]

    renderer = ClassEntityRenderer()
    renderer.load_folder(args.source_folder)

    try:
        renderer.render_pairs(
            args.class_name,
            folder_template_pairs,
            filename_pattern=args.filename,
            leaf_only=not args.all,
        )
        print("\nRendering complete!")
    except RenderError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
