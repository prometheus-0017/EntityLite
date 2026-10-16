"""
SQL-like Query Engine for entity instances.

Supports: Select * from <class> where <key> <oper> <value>

Operators:
- =, == : exact match
- != : not equal
- contains : string containment
- startswith, endswith : string operations
- >, <, >=, <= : comparison
"""

import os
import re
from parser import parse_source, build_dag, get_all_ancestors, EntityInstance, ClassDef


class QueryError(Exception):
    """Query execution error."""
    pass


class QueryEngine:
    """SQL-like query engine for entity instances."""
    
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
    
    def execute(self, query: str) -> list[EntityInstance]:
        """Execute a SQL-like query.
        
        Format: Select * from <class> where <key> <oper> <value>
        """
        # Parse query
        match = re.match(
            r'Select\s+\*\s+from\s+(\w+)(?:\s+where\s+(.+))?',
            query,
            re.IGNORECASE
        )
        
        if not match:
            raise QueryError(f"Invalid query syntax: {query}")
        
        class_name = match.group(1)
        where_clause = match.group(2)
        
        # Validate class exists
        if class_name not in self.classes:
            raise QueryError(f"Class '{class_name}' not found")
        
        # Get all instances of this class and its derived classes
        target_classes = self._get_class_and_derivatives(class_name)
        
        # Filter instances by class
        candidates = [
            inst for inst in self.instances
            if inst.class_name in target_classes
        ]
        
        # Apply WHERE clause if present
        if where_clause:
            candidates = self._apply_where_clause(candidates, where_clause, class_name)
        
        return candidates
    
    def _get_class_and_derivatives(self, class_name: str) -> set[str]:
        """Get the class itself and all classes derived from it (directly or indirectly)."""
        result = {class_name}
        
        # Find all classes that have this class as an ancestor
        for name in self.classes:
            ancestors = get_all_ancestors(name, self.dag)
            if class_name in ancestors:
                result.add(name)
        
        return result
    
    def _apply_where_clause(
        self,
        instances: list[EntityInstance],
        clause: str,
        class_name: str
    ) -> list[EntityInstance]:
        """Apply WHERE clause to filter instances."""
        # Parse: <key> <oper> <value>
        # Support operators: =, ==, !=, contains, startswith, endswith, >, <, >=, <=
        match = re.match(
            r'(\w+)\s+(==|!=|contains|startswith|endswith|>=|<=|>|<|=)\s+(.+)',
            clause.strip()
        )
        
        if not match:
            raise QueryError(f"Invalid WHERE clause: {clause}")
        
        key = match.group(1)
        oper = match.group(2)
        value_str = match.group(3).strip()
        
        # Validate key exists in class
        if not self._key_exists_in_class(key, class_name):
            raise QueryError(
                f"Key '{key}' does not exist in class '{class_name}' or its ancestors"
            )
        
        # Parse value
        value = self._parse_value(value_str)
        
        # Filter instances
        result = []
        for inst in instances:
            if self._matches(inst, key, oper, value):
                result.append(inst)
        
        return result
    
    def _key_exists_in_class(self, key: str, class_name: str) -> bool:
        """Check if a key exists in the class or any of its ancestors."""
        # Check the class itself
        if class_name in self.classes:
            cls = self.classes[class_name]
            if key in cls.fields:
                return True
            
            # Check ancestors
            ancestors = get_all_ancestors(class_name, self.dag)
            for ancestor in ancestors:
                if ancestor in self.classes and key in self.classes[ancestor].fields:
                    return True
        
        return False
    
    def _parse_value(self, value_str: str) -> any:
        """Parse a value string."""
        value_str = value_str.strip()
        
        # String literal
        if (value_str.startswith("'") and value_str.endswith("'")) or \
           (value_str.startswith('"') and value_str.endswith('"')):
            return value_str[1:-1]
        
        # Boolean
        if value_str == "True":
            return True
        if value_str == "False":
            return False
        
        # None
        if value_str == "None":
            return None
        
        # Numbers
        try:
            if '.' in value_str:
                return float(value_str)
            return int(value_str)
        except ValueError:
            pass
        
        return value_str
    
    def _matches(
        self,
        instance: EntityInstance,
        key: str,
        oper: str,
        value: any
    ) -> bool:
        """Check if an instance matches the condition."""
        # Get field value from instance
        field_value = instance.fields.get(key)
        
        if field_value is None:
            return False
        
        # Apply operator
        if oper in ('=', '=='):
            return field_value == value
        elif oper == '!=':
            return field_value != value
        elif oper == 'contains':
            return isinstance(field_value, str) and isinstance(value, str) and value in field_value
        elif oper == 'startswith':
            return isinstance(field_value, str) and isinstance(value, str) and field_value.startswith(value)
        elif oper == 'endswith':
            return isinstance(field_value, str) and isinstance(value, str) and field_value.endswith(value)
        elif oper == '>':
            return field_value > value
        elif oper == '<':
            return field_value < value
        elif oper == '>=':
            return field_value >= value
        elif oper == '<=':
            return field_value <= value
        
        return False


def main():
    """CLI entry point for query engine."""
    import argparse
    
    parser = argparse.ArgumentParser(description='Query entity instances')
    parser.add_argument('folder', help='Folder containing .ent files')
    parser.add_argument('query', help='SQL-like query (e.g., "Select * from Person where age > 25")')
    
    args = parser.parse_args()
    
    engine = QueryEngine()
    engine.load_folder(args.folder)
    
    try:
        results = engine.execute(args.query)
        
        print(f"Found {len(results)} instance(s):\n")
        for inst in results:
            print(f"  {inst.name} = {inst.class_name}({inst.fields})")
            if inst.source_file:
                print(f"    (from {os.path.basename(inst.source_file)})")
            print()
    
    except QueryError as e:
        print(f"Error: {e}", file=os.sys.stderr)
        os.sys.exit(1)


if __name__ == '__main__':
    main()
