# commcare-core as the reference

These run forms and expressions in [commcare-core](https://github.com/dimagi/commcare-core), the code behind
Web Apps and the mobile app, and record what it gives. The records are test fixtures, so the tests need no Java.

- `exprs.py`: the expressions, one list per function, axis or operator, and the form they run in.
- `gen.py`: runs them and writes `../fixtures/xpath_core.json`.
- `forms.py`: whole forms, the answers a screen sends, and the same steps as Web Apps would take them.
- `features.py`: the demo forms, one for each thing a form can do (`../test_features.py`).
- `gen_forms.py`: runs them and writes `../fixtures/forms_core.json`.
- `Oracle.java`: runs a form: answers questions, adds and deletes repeat entries, evaluates expressions, and
  returns the finished submission.
- `Patterns.java`, `gen_patterns.py`: run regular expressions in Java and write `../fixtures/patterns_java.json`.
- `Uni.java`: writes `../../java_unicode.json`, Java's Unicode scripts and blocks, for regular expressions.

To run: build commcare-core's `commcare-cli.jar` (`./gradlew cliJar`, Java 17) and get
`org.gavaghan:geodesy:1.1.3`; then

```bash
export ORACLE_JARS=commcare-cli.jar:geodesy-1.1.3.jar
javac -cp $ORACLE_JARS -d . Oracle.java
python gen.py
python gen_forms.py
javac -d . Patterns.java && python gen_patterns.py
java Uni.java > ../../java_unicode.json
```
