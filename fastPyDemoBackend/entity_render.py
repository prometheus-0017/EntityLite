"""
Entity Template Renderer.

Renders entity instances using templates for different programming languages.
Use case: Unify entity construction across different language programs.

Usage: Provide a class name and a set of folder-template pairs.
For each folder, render all entities of the specified class using the template.
"""

import os
import re
from typing import Dict, List
from jinja2 import Template, Environment, FileSystemLoader
from parser import parse_source, build_dag, get_all_ancestors, EntityInstance, ClassDef


class RenderError(Exception):
    """Rendering error."""
    pass


class EntityRenderer:
    """Template-based entity renderer."""
    
    def __init__(self):
        self.classes = {}
        self.instances = []
        self.dag = {}
    
    def load_folder(self, folder_path: str):
        """Load all .ent files from a folder."""
        if not os.path.isdir(folder_path):
            raise FileNotFoundError(f"Folder not found: {folder_path}")
        
        for filename in os.listdir(folder_path):
            if filename.endswith('.ent'):
                filepath = os.path.join(folder_path, filename)
                with open(filepath, 'r', encoding='utf-8') as f:
                    source = f.read()
                
                result = parse_source(source, source_file=filepath)
                
                # Merge classes
                for name, cls in result.classes.items():
                    if name not in self.classes:
                        self.classes[name] = cls
                
                # Merge instances
                self.instances.extend(result.instances)
        
        # Build DAG from classes dict
        self.dag = {}
        for name, cls in self.classes.items():
            self.dag[name] = [b for b in cls.bases if b in self.classes]
    
    def render_class(
        self,
        class_name: str,
        template_str: str,
        output_folder: str,
        filename_pattern: str = "{name}.txt"
    ):
        """Render all instances of a class (and its derivatives) using a template.
        
        Args:
            class_name: The class name to render
            template_str: Jinja2 template string
            output_folder: Output folder for rendered files
            filename_pattern: Pattern for output filenames (supports {name}, {class})
        """
        if class_name not in self.classes:
            raise RenderError(f"Class '{class_name}' not found")
        
        # Get all instances of this class and its derivatives
        target_classes = self._get_class_and_derivatives(class_name)
        
        candidates = [
            inst for inst in self.instances
            if inst.class_name in target_classes
        ]
        
        if not candidates:
            print(f"No instances found for class '{class_name}'")
            return
        
        # Create output folder
        os.makedirs(output_folder, exist_ok=True)
        
        # Render each instance
        env = Environment()
        template = env.from_string(template_str)
        
        for inst in candidates:
            # Prepare context
            context = {
                'name': inst.name,
                'class_name': inst.class_name,  # Use class_name instead of class
                'class': inst.class_name,  # Keep 'class' for backward compatibility
                'fields': inst.fields,
                'instance': inst,
            }
            # Add all fields directly to context for easy access
            context.update(inst.fields)
            
            # Render
            output = template.render(context)
            
            # Generate filename
            filename = filename_pattern.format(
                name=inst.name,
                class_name=inst.class_name
            )
            filepath = os.path.join(output_folder, filename)
            
            # Write output
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(output)
            
            print(f"Rendered: {filepath}")
    
    def _get_class_and_derivatives(self, class_name: str) -> set[str]:
        """Get the class itself and all classes derived from it."""
        result = {class_name}
        
        for name in self.classes:
            ancestors = get_all_ancestors(name, self.dag)
            if class_name in ancestors:
                result.add(name)
        
        return result
    
    def render_multiple(
        self,
        class_name: str,
        folder_template_pairs: List[tuple[str, str]],
        filename_pattern: str = "{name}.txt"
    ):
        """Render to multiple folders with different templates.
        
        Args:
            class_name: The class name to render
            folder_template_pairs: List of (output_folder, template_path) tuples
            filename_pattern: Pattern for output filenames
        """
        for output_folder, template_path in folder_template_pairs:
            if not os.path.isfile(template_path):
                raise RenderError(f"Template not found: {template_path}")
            
            with open(template_path, 'r', encoding='utf-8') as f:
                template_str = f.read()
            
            print(f"\nRendering to {output_folder} using {template_path}:")
            self.render_class(class_name, template_str, output_folder, filename_pattern)


def main():
    """CLI entry point for entity renderer."""
    import argparse
    
    parser = argparse.ArgumentParser(
        description='Render entity instances using templates',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Render Person class to Python output using python.tpl template
  %(prog)s entities/ Person output/ python.tpl
  
  # Render with custom filename pattern
  %(prog)s entities/ Person output/ python.tpl --filename "{name}_entity.py"
  
  # Multiple folder-template pairs
  %(prog)s entities/ Person py_out/ python.tpl js_out/ javascript.tpl
        """
    )
    
    parser.add_argument('source_folder', help='Folder containing .ent files')
    parser.add_argument('class_name', help='Class name to render')
    parser.add_argument('pairs', nargs='+', help='Pairs of (output_folder, template_path)')
    parser.add_argument('--filename', default='{name}.txt',
                       help='Output filename pattern (supports {name}, {class_name})')
    
    args = parser.parse_args()
    
    # Parse pairs
    if len(args.pairs) % 2 != 0:
        parser.error("Pairs must be (output_folder, template_path) tuples")
    
    folder_template_pairs = []
    for i in range(0, len(args.pairs), 2):
        output_folder = args.pairs[i]
        template_path = args.pairs[i + 1]
        folder_template_pairs.append((output_folder, template_path))
    
    # Load and render
    renderer = EntityRenderer()
    renderer.load_folder(args.source_folder)
    
    try:
        renderer.render_multiple(args.class_name, folder_template_pairs, args.filename)
        print(f"\nRendering complete!")
    except RenderError as e:
        print(f"Error: {e}", file=os.sys.stderr)
        os.sys.exit(1)


if __name__ == '__main__':
    main()
