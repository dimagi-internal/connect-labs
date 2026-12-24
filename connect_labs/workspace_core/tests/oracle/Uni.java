import java.util.*;
import java.util.function.IntPredicate;
import java.util.regex.Pattern;

/** Writes ../../java_unicode.json: the characters of Java's own scripts, blocks, categories and named classes.
 *  A set that was written before is named: "=section/NAME". */
public class Uni {
  static final StringBuilder out = new StringBuilder("{");

  static String spans(IntPredicate in) {
    StringBuilder b = new StringBuilder();
    int start = -1;
    for (int c = 0; c <= 0x110000; c++) {
      boolean yes = c < 0x110000 && in.test(c);
      if (yes && start < 0) start = c;
      if (!yes && start >= 0) {
        b.append(b.length() > 0 ? " " : "").append(Integer.toHexString(start));
        if (c - 1 > start) b.append("-").append(Integer.toHexString(c - 1));
        start = -1;
      }
    }
    return b.toString();
  }

  static final Map<String, String> written = new HashMap<>();

  static String once(String section, String name, String spans) {
    String before = written.putIfAbsent(spans, "=" + section + "/" + name);
    return before == null || before.length() > spans.length() ? spans : before;
  }

  static void section(String name, Map<String, IntPredicate> sets) {
    out.append(out.length() > 1 ? ",\n" : "").append("\"" + name + "\": {");
    int i = 0;
    for (var e : sets.entrySet())
      out.append(i++ > 0 ? ",\n" : "\n").append("\"" + e.getKey() + "\": \"" + once(name, e.getKey(), spans(e.getValue())) + "\"");
    out.append("}");
  }

  static IntPredicate regex(String p) {
    Pattern compiled = Pattern.compile(p);
    return c -> compiled.matcher(new String(Character.toChars(c))).matches();
  }

  public static void main(String[] a) {
    Map<String, IntPredicate> scripts = new TreeMap<>(), blocks = new LinkedHashMap<>(), gc = new TreeMap<>();
    for (var s : Character.UnicodeScript.values())
      if (s != Character.UnicodeScript.UNKNOWN) scripts.put(s.name(), c -> Character.UnicodeScript.of(c) == s);
    for (int c = 0; c < 0x110000; c++) {
      var b = Character.UnicodeBlock.of(c);
      if (b != null) blocks.putIfAbsent(b.toString(), x -> Character.UnicodeBlock.of(x) == b);
    }
    for (String s : ("Cn Lu Ll Lt Lm Lo Mn Me Mc Nd Nl No Zs Zl Zp Cc Cf Co Cs Pd Ps Pe Pc Po Sm Sc Sk So Pi Pf").split(" "))
      gc.put(s, regex("\\p{" + s + "}"));
    section("scripts", scripts);
    section("blocks", blocks);
    section("categories", gc);
    Map<String, IntPredicate> binary = new TreeMap<>(), methods = new TreeMap<>(), unicode = new TreeMap<>();
    for (String s : ("ALPHABETIC LETTER IDEOGRAPHIC LOWERCASE UPPERCASE TITLECASE WHITE_SPACE CONTROL PUNCTUATION HEX_DIGIT "
        + "ASSIGNED NONCHARACTER_CODE_POINT DIGIT ALNUM BLANK GRAPH PRINT WORD JOIN_CONTROL").split(" "))
      try { binary.put(s, regex("\\p{Is" + s + "}")); } catch (java.util.regex.PatternSyntaxException e) { }
    for (String s : ("LowerCase UpperCase Alphabetic Ideographic TitleCase Digit Defined Letter LetterOrDigit JavaIdentifierStart "
        + "JavaIdentifierPart UnicodeIdentifierStart UnicodeIdentifierPart IdentifierIgnorable SpaceChar Whitespace ISOControl "
        + "Mirrored").split(" "))
      methods.put(s, regex("\\p{java" + s + "}"));
    // the classes that (?U) changes
    for (String s : "Lower Upper ASCII Alpha Digit Alnum Punct Graph Print Blank Cntrl XDigit Space".split(" "))
      unicode.put(s, regex("(?U)\\p{" + s + "}"));
    for (String s : "w d s".split(" ")) unicode.put(s, regex("(?U)\\" + s));
    section("binary", binary);
    section("methods", methods);
    section("unicode", unicode);
    out.append(",\n\"short script names\": {");
    int n = 0;
    for (int i = 0; i < 26 * 26 * 26 * 26; i++) {
      String s = "" + (char) ('A' + i / 17576) + (char) ('A' + i / 676 % 26) + (char) ('A' + i / 26 % 26) + (char) ('A' + i % 26);
      try {
        String full = Character.UnicodeScript.forName(s).name();
        if (!full.equals(s) && !full.equals("UNKNOWN")) out.append(n++ > 0 ? ",\n" : "\n").append("\"" + s + "\": \"=scripts/" + full + "\"");
      } catch (IllegalArgumentException e) { }
    }
    System.out.print(out.append("}}\n"));
  }
}
