"""Run every pattern on every text with Java's own regular expressions, and write where each matches to
../fixtures/patterns_java.json: "start-end" for each match, "none", or "E" when Java refuses the pattern.

    javac -d . Patterns.java && python gen_patterns.py
"""

import json
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PATTERNS = [
    '(?x) a b # c\n +', '(?x)[ a-c ]+', '(?x)a\\ b', '(?x: a | b )c', '(?d)a$', '(?d).+', '(?dm)^a$', '(?d)a\\Z',
    '(?m)^a$', '(?iu)É', '(?i)É', '(?i)é', '(?ui)straße', '(?U)\\w+', '(?U)\\d+', '(?U)\\s', '(?U)\\bé', '\\bé',
    '\\b\\w', 'é\\b', '\\Bé', '(?U)\\p{Alpha}+', '(?U)\\p{Upper}+', '(?U)\\p{Lower}+', '(?U)\\p{Punct}', '(?U)\\W',
    '(?U)[\\w-]+', '\\p{IsAlphabetic}+', '\\p{IsUppercase}', '\\p{IsLowercase}+', '\\p{IsWhite_Space}',
    '\\p{IsIdeographic}', '\\p{IsHex_Digit}+', '\\p{IsJoin_Control}', '\\p{IsAssigned}+',
    '\\p{IsNoncharacter_Code_Point}', '\\p{IsTitlecase}', '\\p{IsPunctuation}', '\\p{IsControl}',
    '\\p{javaUpperCase}', '\\p{javaMirrored}', '\\p{javaJavaIdentifierStart}+', '\\p{javaAlphabetic}+',
    '\\p{javaIdeographic}', '\\p{javaWhitespace}', '\\p{javaSpaceChar}', '\\p{javaIdentifierIgnorable}',
    '\\p{javaDefined}+', '\\p{javaLetterOrDigit}+', '(?<=a{1,3})b', '(?<=ab?)c', '(?<=(?:a|bc){1,2})d',
    '(?<!a{1,2}b)c', '(?<=a+)b', '(?<=(a|bc))d', '(?<=^a?)b', '(?<=\\d{2,4}-)x', '(?<!\\d{1,3})x', '(?<=[ab]{0,2}c)d',
    '(?<=a*)b', '(?<=a{2,})b', '(?i)[a-z]+', '(?iu)[à-é]+', '(?iu)[^é]', '(?s).+', '(?U:\\w)\\w', '(?x)a{2}',
    '(?x)a {2}', '(?ix)A b', '(?-x)a b', '(?x)(?-x)a b', '(?x)[#]a', '(?x)a\\#', '(?u)é', '(?xd)a#c\rb', '(?x)a#c\rb',
    '(?iU)É+', '\\X', '\\b{g}', '\\p{Foo}', '(?z)a', '(?<=(?:ab|c)?d)e', '(?<=a|bb|ccc)d', '\\p{IsEmoji}',
    '\\p{javaTitleCase}', '\\p{javaISOControl}', '(?iu)ſ', '(?iu)k', '(?i)k', '(?iu)ß', '(?iu)[k]', '(?iu)i',
    '(?iu)ı', '\\p{IsL}+', '\\w+', '(?U)\\p{Space}+', '(?U)\\p{Graph}+', '(?U)\\p{Alnum}+', '(?U)\\p{Print}+',
    '(?U)\\p{Blank}', '(?U)\\p{Cntrl}', '(?U)\\p{XDigit}+', '(?U)\\p{Digit}+', '(?U)\\p{ASCII}+', '(?x)( ?:a)',
    '(?x)a | b', '(?x)[a #b]+', '(?x)[a-  c]+', '(?x)a + +', '(?x)a + ?', '(?i)[^a]+', '(?i)[^a-c]', '(?iu)[^k]',
    '(?i)\\p{Lower}+', '(?i)\\p{Lu}+', '(?i)\\p{IsLowercase}', '(?iU)\\p{Upper}+', '(?i)[\\p{Lu}]', '(?i)(a)\\1',
    '(?iu)(é)\\1', '(?i)(?<n>a)\\k<n>', '(?i)\\Qab\\E', '(?U)(?-U)(?i)É', '(?iu)(?-u)É', '(?i:a)b', '(?<=ba+)c',
    '(?<=a+b)c', '(?<=b{2,}c)d', '(?<=(?:ab)+)d', '(?<=(?:a+))b', '(?<=a|b+)c', '(?<=[ab]+)c', '(?<=(?:a|b){1,2})c',
    '(?<=(?:ab){1,2})d', '(?<=(ab){1,2})d', '(?<=(?:ab){2})d', '(?<=(?:a|b){2})c', '(?<!a+)b', '(?<!\\w{1,3})d',
    '(?<=\\bab{0,2})c', '(?<=(?<!a)b)c', '(?<=(?=b)b)c', '(?<=(a)b)(c)\\2', '(?<=\\R)a', '(?<=a?b?)c',
    '(?<=\\Qab\\E{1,2})c', '(?<=a{0}b)c', '(?<=a++)b', '(?<=a+?)b', '(?<=a{2}+)b', '(?d)[^a]+', '(?m)$', '$', '\\Z',
    '(?d)$', '(?dm)$', '(?dm)^', '(?m)^', '\\R', '(?a)b', 'a(?i)b|c', '(a(?i)b)c', '(?i)a(?-i)b', '(?iu)ǅ',
    '(?iu)[ß-ü]', '(?U)\\w\\b', '(?U)\\B\\w', '[^\\W\\d]+', '(?U)[^\\W\\d]+', '\\p{Lo}', '\\p{L1}+', '\\p{LD}+',
    '\\p{all}+', '\\p{LC}+', '\\p{M}', '\\p{javaUppercase}', '\\p{IsLatin}+', '\\p{InGreek}', '\\p{IsGc=Lu}',
    '\\p{gc=Lu}', '\\p{sc=Latn}', '\\p{Lx}', '\\p{^L}', '\\P{L}+',
]  # fmt: skip
TEXTS = [
    'ab', 'a b', 'aab', 'abb', 'a', 'a\n', 'a\r\n', 'a\r', 'a\nb', 'ca\na\n', 'É', 'é', 'Éé x', 'straße STRASSE',
    'été_1 ٣٤', '\xa0 \u2003', 'aé b', 'é a é', '日本', 'ab-c', 'x1f', 'a\u200db', '́e', 'é', 'ǅ', '!«»$+', '\x07',
    'b', 'c', 'abc', 'bcd', 'bcbcd', 'aaab', 'ad', 'acd', 'abcd', '12-x', '12345-x', 'x', '1x', 'aac', 'xb', 'aaaab',
    'AbZé', 'àÉ', 'aa', 'a#', '#a', 'AB', 'a b c', 'a\rb', 'ſsS', 'K k', 'ßẞ', 'ıiIİ', '😀', '(ab)', 'de', 'abde',
    'cde', 'dde', 'bbd', 'cccd', 'ⅷ', 'a+b ', '\x1c', 'aaa', 'a  c', '\ufdd0', 'aA', 'Aa', 'bac', 'bbcd', 'bbbcd',
    'ababd', 'aabbc', 'bab c', 'áb́́ c', '́a', '_́a', 'ab ab.c', '\n', '\n\n', 'a\n\n', 'a\r\n\r\n', 'abab',
]  # fmt: skip

if __name__ == "__main__":
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", suffix=".txt") as f:
        f.write("\2".join(f"{p}\1{t}" for p in PATTERNS for t in TEXTS))
        f.flush()
        got = subprocess.run(["java", "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8", "-cp", HERE, "Patterns", f.name],
                             check=True, capture_output=True, text=True).stdout.splitlines()  # fmt: skip
    assert len(got) == len(PATTERNS) * len(TEXTS)
    rows = {p: got[i * len(TEXTS) : (i + 1) * len(TEXTS)] for i, p in enumerate(PATTERNS)}
    rows = {p: "E" if set(r) == {"E"} else r for p, r in rows.items()}
    lines = ",\n".join(f"{json.dumps(p)}: {json.dumps(r)}" for p, r in rows.items())
    out = f'{{"texts": {json.dumps(TEXTS)},\n"patterns": {{\n{lines}\n}}}}\n'
    (HERE.parent / "fixtures/patterns_java.json").write_text(out)
    print(len(got))
