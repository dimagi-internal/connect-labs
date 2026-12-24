import java.nio.file.*;
import java.util.regex.*;

/** Where a pattern matches a text, for each `pattern U+0001 text` of a file, split by U+0002 (gen_patterns.py). */
public class Patterns {
  public static void main(String[] args) throws Exception {
    for (String line : Files.readString(Path.of(args[0])).split("\u0002")) {
      String[] p = line.split("\u0001", -1);
      StringBuilder found = new StringBuilder();
      try {
        Matcher m = Pattern.compile(p[0]).matcher(p[1]);
        for (int n = 0; n < 50 && m.find(); n++) found.append(m.start()).append('-').append(m.end()).append(' ');
        System.out.println(found.length() == 0 ? "none" : found.toString().trim());
      } catch (PatternSyntaxException e) {
        System.out.println("E");
      }
    }
  }
}
