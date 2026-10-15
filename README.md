# EntityLite

自研 DSL「Entity Language」工具链:用 Python 语法子集声明实体,数据即 `.ent` 纯文本文件(无数据库)。包含解析器、语义校验器、SQL 引擎、代码生成、语言服务器(LSP)与 Web 编辑器。

## 核心设计:实例即派生类

没有"实例"概念,一条数据就是一个派生类:

```python
class Person:
    pk: id          # 主键声明
    id: str
    name: str
    age: int

class Alice(Person):    # 这行派生就是实体本身
    id = 'P001'
    name = 'Alice'
    age = 30

class Teacher:
    students: list[Person]   # 字段引用其他实体,以 pk 标识
```

## 后端 fastPyDemoBackend(Python)

| 模块 | 特殊功能点 |
|---|---|
| `parser.py` | 基于 parso 的容错解析;自定义类型 `union['f','m']` / `Union[A,B]` 字面量联合、`Optional[T]`、`null`;`pk:` 主键声明 |
| `validator.py` | 语义校验:循环继承、基类存在、多继承字段类型兼容/收窄、叶子类字段完备性、pk 类型与唯一性 |
| `class_query.py` | 无实例模型的类查询,返回类及其全部(直接+间接)派生:`Select * from Person where age > 25`;操作符 `contains` / `startswith` / `endswith` / 比较符;字段不存在时先校验再匹配 |
| `sql_engine.py` | 基于 sqlglot 全语法、自研执行的标准 SQL 引擎:`like` / `between` / `in` / `group by` / 聚合 / `distinct`;**可插拔**——FROM 数据源注册表、函数注入、运算符表覆写、语句处理器注入;无限点号路径(`a.b.c`)与跨实体 pk 解引用;`entity` 列直接引用实体名 |
| `class_render.py` / `entity_render.py` | Jinja2 模板将实体生成 Python / Java / JavaScript 代码(`examples/templates/`) |
| `server.py` | 自研 WebSocket JSON-RPC 语言服务器(`ws://127.0.0.1:3000`):实时诊断、上下文补全(union 成员、pk 引用值补全)、`entity/completeFields` 一键补全缺失字段、`entity/rename` 作用域重命名(可选同步基类/派生类同名属性) |

测试:`test_pk_feature.py`、`test_sql_engine.py`(断言式)。

## 前端 fastPyDemo(Vue3 + TypeScript + Vite + Monaco)

- Monaco 编辑器 + monaco-languageclient,经 Vite 代理 `/lsp` 连接语言服务器
- Ctrl+I 补全缺失字段,F2 重命名;状态栏显示 LSP 连接状态

## 启动

```bash
# 后端
cd fastPyDemoBackend
pip install -r requirements.txt
python server.py

# 前端
cd fastPyDemo
npm install
npm run dev    # http://localhost:3173
```

引擎支持 CLI 直用:

```bash
python sql_engine.py examples/class_model "select name from Employee where salary > 70000"
python class_query.py examples/class_model "Select * from Person where age > 25"
```

## 示例

- `examples/entities.ent` — 类 + 实例(旧模型)
- `examples/class_model/entities.ent` — pk + 派生式实体(当前模型)
- `examples/templates/` — 三语言渲染模板
