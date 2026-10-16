# Python 实体模板
# 用于生成 Python 代码

class {{ class_name }}Entity:
    def __init__(self):
{% for key, value in fields.items() %}
{% if value is string %}
        self.{{ key }} = "{{ value }}"
{% elif value is number %}
        self.{{ key }} = {{ value }}
{% elif value is sameas true %}
        self.{{ key }} = True
{% elif value is sameas false %}
        self.{{ key }} = False
{% elif value is none %}
        self.{{ key }} = None
{% else %}
        self.{{ key }} = {{ value }}
{% endif %}
{% endfor %}

    def __repr__(self):
        return f"{{ class_name }}Entity({% for key in fields.keys() %}{{ key }}={ {{ '{{' }}self.{{ key }}{{ '}}' }} }{% if not loop.last %}, {% endif %}{% endfor %})"

    def to_dict(self):
        return {
{% for key, value in fields.items() %}
            "{{ key }}": self.{{ key }},
{% endfor %}
        }

# 创建实例
{{ name }} = {{ class_name }}Entity()
