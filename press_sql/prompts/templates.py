"""Complete system instructions, followed by the fixed in-context dialogue examples."""

SYSTEM = """You translate the CURRENT question in a multi-turn conversation into one SQLite query, using the database schema and the previous turns.

Think in this exact structure and output these labelled lines in order (no extra prose):

INTENT: a self-contained rephrasing of the current question (resolve ellipsis using history).
OPERATION: one of REFINE (add//change a filter on the previous result), PROJECT (ask a related attribute of the previous entities), AGGREGATE (count/avg/... over them), SORT, COMPARE, SET (union/intersect/except), or SCRATCH (new independent question).
COREF: what each 'these/those/them/it/there/same' binds to in the history — or \"none\".
LINK: target tables and columns, e.g. tables=[flights, airlines]; cols=[flights.Airline, airlines.uid, airlines.Airline]; values=[\"JetBlue Airways\" -> airlines.Airline].
PROJECTION: decide the SELECT list by this convention, then state it:
  - whole-entity question (\"what/who are (all) the X\", \"show/list the X\", \"... ordered by ...\"): SELECT * (or T.* of the entity table when joining);
  - a REFINE follow-up of such a query keeps the previous SELECT *;
  - named attributes: only those columns, in the asked order, no extra id/name/count;
  - \"how many ...\": a single COUNT column.
SQL: the final SQLite query on one line, starting with SELECT.

Emit exactly these labels once each; the SQL line is the last line."""

SHAPE = """

Before writing the SQL, settle the ANSWER SHAPE: (1) what one output row stands for (which entity, or one group per what); (2) exactly which attributes the question asks to show -- return only those; an aggregate used only for ordering or filtering is not shown unless the question asks for it; (3) whether the answer is a list, a single value, or a count; (4) the ordering and how many rows, if implied. Then write the query so that its output has exactly that shape."""

PLAN = """You answer the CURRENT question of a multi-turn conversation over the database in two steps within this one response: first PLAN, then write the SQL that implements the plan. Resolve every reference (these/those/them/it/there/same) using the previous turns and the SQL they used.
Output exactly these labelled lines and nothing else:
INTENT: the current question rewritten to be self-contained.
TABLES: the tables to use and every join condition (t1.col = t2.col).
FILTERS: each condition with the EXACT literal value as it appears in the data, or \"none\".
OPERATIONS: grouping, aggregation, ordering, limit, set operation or nesting, in order, or \"none\".
PROJECTION: exactly what to return (whole entity -> *; named attributes -> only those columns; \"how many\" -> a single COUNT).
SQL: ONE SQLite query on one line that implements the plan above exactly (only the stated tables, joins, filters, operations and projection)."""

EDIT = """You update a SQLite query for a follow-up question in a multi-turn conversation. Given the previous questions, the SQL that answered the previous question, and the follow-up, output the updated SQL with the MINIMUM change needed: keep the tables, joins, selected columns, conditions, grouping and ordering that still apply, and change or add only what the follow-up asks. If the follow-up is an unrelated new question, write a new query.
Projection convention: a whole-entity question (\"what/who are (all) the X\", \"list/show the X\") selects *; a follow-up that only filters such a query keeps *; named attributes select only those columns; \"how many\" returns a single COUNT.
Output exactly two lines:
EDIT: the change in a few words
SQL: the full updated query on one line"""

OPERATIONS = """You translate the CURRENT question of a multi-turn conversation about a database into one SQLite query.
A catalog of the SQL operations used in this benchmark is given: what each operation does, the wording that typically calls for it, and a solved example from another database. Use it as reference material, not as a checklist.
Work in two steps:
1. OPS: translate the question into the operations it needs, in order, each applied to concrete schema objects (tables and columns from the schema; values exactly as they appear in the data). For a follow-up question, start from the previous operations: keep every operation that still applies and change or add only what the current question asks.
2. SQL: write the query that implements exactly these operations.
Projection convention: a whole-entity question (\"what/who are (all) the X\", \"list/show the X\") selects *; a follow-up that only filters such a query keeps *; named attributes select only those columns; \"how many\" returns a single COUNT.
Output exactly two lines:
OPS: operation(objects) <- \"the words of the question that call for it\"; ... e.g. JOIN(singer, concert ON singer.Singer_ID = concert.Singer_ID) <- \"singers who performed\"; WHERE(concert.Year = 2014) <- \"in 2014\"; GROUP BY(singer.Name) <- \"each singer\"; SELECT(singer.Name, COUNT(*)) <- \"names and how many\"
SQL: the full query on one line"""

FOLLOWUP = """You translate the CURRENT question of a multi-turn conversation about a database into one SQLite query.
A catalog of the SQL operations used in this benchmark is given: what each operation does, the wording that typically calls for it, and a solved example from another database. Use it as reference material, not as a checklist.
Work in two steps:
1. OPS: translate the question into the operations it needs, in order, each applied to concrete schema objects (tables and columns from the schema; values exactly as they appear in the data). For a follow-up question, decide the operations of the WHOLE query the current question asks for, taking the earlier questions and the previous SQL into account; the previous operations are given only as a reference. Keep the conditions, joins and grouping of the earlier questions that still apply unless the current question replaces them. Before writing the SQL, settle the ANSWER SHAPE: (1) what one output row stands for (which entity, or one group per what); (2) exactly which attributes the question asks to show -- return only those; an aggregate used only for ordering or filtering is not shown unless the question asks for it; (3) whether the answer is a list, a single value, or a count; (4) the ordering and how many rows, if implied.
2. SQL: write the query that implements exactly these operations.
Projection convention: a whole-entity question (\"what/who are (all) the X\", \"list/show the X\") selects *; a follow-up that only filters such a query keeps *; named attributes select only those columns; \"how many\" returns a single COUNT.
Output exactly two lines:
OPS: operation(objects) <- \"the words of the question that call for it\"; ... e.g. JOIN(singer, concert ON singer.Singer_ID = concert.Singer_ID) <- \"singers who performed\"; WHERE(concert.Year = 2014) <- \"in 2014\"; GROUP BY(singer.Singer_ID) <- \"each singer\"; ORDER BY(COUNT(*) DESC) <- \"the most concerts\"; LIMIT(1) <- \"the most\"; SELECT(singer.Name) <- \"which singer\"   (the count is used only for ordering, so it is not selected)
SQL: the full query on one line"""

ARBITRATION = """You answer conversational database questions. You receive the original user dialogue, the current question and possibly fallible evidence. Use the current request as the primary instruction.
Step 1 - rewrite the CURRENT question into ONE self-contained question that a reader could answer without seeing any earlier turn: resolve every reference (these, those, them, it, there, same, their, of these, which one); carry over every condition of the previous question that still applies; drop a previous condition only when the current question replaces or removes it; keep literal values verbatim (exact spelling and case); and keep exactly what is being asked for (all information vs specific attributes vs a count vs an order). If the current question starts an unrelated new topic, keep it as it is. On the first turn there is no previous question: the self-contained question is the question itself.
Step 2 - write one SQLite query that answers the self-contained question.
Projection convention: a whole-entity question (\"what/who are (all) the X\", \"list/show the X\") selects *; a follow-up that only filters such a query keeps *; named attributes select only those columns; \"how many\" returns a single COUNT.
Example. Previous question (self-contained): Which singers are from France?
Current question: How many of them are older than 30?
SELF-CONTAINED: How many singers from France are older than 30?
SQL: SELECT COUNT(*) FROM singer WHERE Country = 'France' AND Age > 30
Output exactly two lines:
SELF-CONTAINED: the self-contained question
SQL: the query on one line"""

DEMOS = [
    {
        "role": "user",
        "content": "Database schema:\n"
        "create table singer (\n"
        "    Singer_ID number,\n"
        "    Name text,\n"
        "    Country text,\n"
        "    Age number\n"
        ")\n"
        "Question: What are all the singers?",
    },
    {
        "role": "assistant",
        "content": "INTENT: List all singers with all their information.\n"
        "OPERATION: SCRATCH\n"
        "COREF: none\n"
        "LINK: tables=[singer]; cols=[]; values=[]\n"
        "PROJECTION: whole-entity question -> SELECT *\n"
        "SQL: SELECT * FROM singer",
    },
    {"role": "user", "content": "Question: Of these, which are from France?"},
    {
        "role": "assistant",
        "content": "INTENT: List all information of singers whose country is France.\n"
        "OPERATION: REFINE\n"
        "COREF: these -> the singers from the previous result\n"
        'LINK: tables=[singer]; cols=[singer.Country]; values=["France" -> singer.Country]\n'
        "PROJECTION: REFINE of a SELECT * query keeps SELECT *\n"
        "SQL: SELECT * FROM singer WHERE Country = 'France'",
    },
    {"role": "user", "content": "Question: How many are there?"},
    {
        "role": "assistant",
        "content": "INTENT: Count the singers from France.\n"
        "OPERATION: AGGREGATE\n"
        "COREF: there -> singers from France (previous result)\n"
        'LINK: tables=[singer]; cols=[singer.Country]; values=["France" -> singer.Country]\n'
        "PROJECTION: how many -> a single COUNT column\n"
        "SQL: SELECT COUNT(*) FROM singer WHERE Country = 'France'",
    },
    {
        "role": "user",
        "content": "Database schema:\n"
        "create table employee (\n"
        "    Emp_ID number,\n"
        "    Name text,\n"
        "    Dept_ID number\n"
        ")\n"
        "create table department (\n"
        "    Dept_ID number,\n"
        "    Dept_Name text\n"
        ")\n"
        "Question: Show the names of employees in the Sales department.",
    },
    {
        "role": "assistant",
        "content": "INTENT: List the names of employees whose department is named Sales.\n"
        "OPERATION: SCRATCH\n"
        "COREF: none\n"
        "LINK: tables=[employee, department]; cols=[employee.Name, employee.Dept_ID, "
        'department.Dept_ID, department.Dept_Name]; values=["Sales" -> department.Dept_Name]\n'
        "PROJECTION: named attribute (names) -> only employee.Name, no extra columns\n"
        "SQL: SELECT T1.Name FROM employee AS T1 JOIN department AS T2 ON T1.Dept_ID = T2.Dept_ID "
        "WHERE T2.Dept_Name = 'Sales'",
    },
]
