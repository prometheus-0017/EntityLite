// Java 实体模板
// 用于生成 Java 代码

public class {{ class_name }}Entity {
{% for key, value in fields.items() %}
{% if value is string %}
    private String {{ key }};
{% elif value is number %}
{% if value is integer %}
    private int {{ key }};
{% else %}
    private double {{ key }};
{% endif %}
{% elif value is sameas true or value is sameas false %}
    private boolean {{ key }};
{% else %}
    private Object {{ key }};
{% endif %}
{% endfor %}

    public {{ class_name }}Entity() {
{% for key, value in fields.items() %}
{% if value is string %}
        this.{{ key }} = "{{ value }}";
{% elif value is number %}
        this.{{ key }} = {{ value }};
{% elif value is sameas true %}
        this.{{ key }} = true;
{% elif value is sameas false %}
        this.{{ key }} = false;
{% endif %}
{% endfor %}
    }

{% for key, value in fields.items() %}
{% if value is string %}
    public String get{{ key.capitalize() }}() { return {{ key }}; }
    public void set{{ key.capitalize() }}(String {{ key }}) { this.{{ key }} = {{ key }}; }
{% elif value is number %}
{% if value is integer %}
    public int get{{ key.capitalize() }}() { return {{ key }}; }
    public void set{{ key.capitalize() }}(int {{ key }}) { this.{{ key }} = {{ key }}; }
{% else %}
    public double get{{ key.capitalize() }}() { return {{ key }}; }
    public void set{{ key.capitalize() }}(double {{ key }}) { this.{{ key }} = {{ key }}; }
{% endif %}
{% endif %}
{% endfor %}

    @Override
    public String toString() {
        return "{{ class_name }}Entity{" +
{% for key in fields.keys() %}
                "{{ key }}=" + {{ key }} +
{% if not loop.last %}
                ", " +
{% endif %}
{% endfor %}
                "}";
    }
}

// 创建实例
{{ class_name }}Entity {{ name }} = new {{ class_name }}Entity();
