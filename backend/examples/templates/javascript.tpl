// JavaScript 实体模板
// 用于生成 JavaScript/TypeScript 代码

interface {{ class_name }} {
{% for key, value in fields.items() %}
{% if value is string %}
    {{ key }}: string;
{% elif value is number %}
    {{ key }}: number;
{% elif value is sameas true or value is sameas false %}
    {{ key }}: boolean;
{% else %}
    {{ key }}: any;
{% endif %}
{% endfor %}
}

const {{ name }}: {{ class_name }} = {
{% for key, value in fields.items() %}
{% if value is string %}
    {{ key }}: "{{ value }}"{% if not loop.last %},{% endif %}
{% elif value is number %}
    {{ key }}: {{ value }}{% if not loop.last %},{% endif %}
{% elif value is sameas true %}
    {{ key }}: true{% if not loop.last %},{% endif %}
{% elif value is sameas false %}
    {{ key }}: false{% if not loop.last %},{% endif %}
{% elif value is none %}
    {{ key }}: null{% if not loop.last %},{% endif %}
{% else %}
    {{ key }}: {{ value }}{% if not loop.last %},{% endif %}
{% endif %}
{% endfor %}
};

export { {{ name }} };
