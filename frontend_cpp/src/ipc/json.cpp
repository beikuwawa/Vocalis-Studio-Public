#include "ipc/json.h"

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace vocalis::json {
namespace {

constexpr int kMaxDepth = 64;

const Value kNullValue{};

// 严格 UTF-8 校验（拒绝代理区编码、超长序列、> U+10FFFF）。
bool valid_utf8(const std::string& s, size_t* bad_at) {
  size_t i = 0;
  const size_t n = s.size();
  while (i < n) {
    const unsigned char c = static_cast<unsigned char>(s[i]);
    if (c < 0x80) { ++i; continue; }
    int follow = 0;
    uint32_t cp = 0;
    if ((c & 0xE0) == 0xC0) { follow = 1; cp = c & 0x1F; }
    else if ((c & 0xF0) == 0xE0) { follow = 2; cp = c & 0x0F; }
    else if ((c & 0xF8) == 0xF0) { follow = 3; cp = c & 0x07; }
    else { *bad_at = i; return false; }
    if (i + follow >= n) { *bad_at = i; return false; }
    for (int k = 1; k <= follow; ++k) {
      const unsigned char cc = static_cast<unsigned char>(s[i + k]);
      if ((cc & 0xC0) != 0x80) { *bad_at = i; return false; }
      cp = (cp << 6) | (cc & 0x3F);
    }
    if ((follow == 1 && cp < 0x80) || (follow == 2 && cp < 0x800) ||
        (follow == 3 && cp < 0x10000) || cp > 0x10FFFF ||
        (cp >= 0xD800 && cp <= 0xDFFF)) {
      *bad_at = i; return false;
    }
    i += follow + 1;
  }
  return true;
}

void append_utf8(std::string& out, uint32_t cp) {
  if (cp < 0x80) {
    out.push_back(static_cast<char>(cp));
  } else if (cp < 0x800) {
    out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
    out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
  } else if (cp < 0x10000) {
    out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
    out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
    out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
  } else {
    out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
    out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
    out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
    out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
  }
}

class Parser {
 public:
  explicit Parser(const std::string& s) : s_(s) {}

  bool parse(Value* out, std::string* err) {
    skip_ws();
    if (!parse_value(out, 0)) { *err = err_; return false; }
    skip_ws();
    if (pos_ != s_.size()) {
      *err = "trailing bytes at " + std::to_string(pos_);
      return false;
    }
    return true;
  }

 private:
  void fail_str(std::string msg) { if (err_.empty()) err_ = std::move(msg); }

  void skip_ws() {
    while (pos_ < s_.size()) {
      const char c = s_[pos_];
      if (c == ' ' || c == '\t' || c == '\n' || c == '\r') ++pos_;
      else break;
    }
  }

  bool parse_value(Value* out, int depth) {
    if (depth > kMaxDepth) { fail_str("depth limit at " + std::to_string(pos_)); return false; }
    if (pos_ >= s_.size()) { fail_str("unexpected end"); return false; }
    const char c = s_[pos_];
    switch (c) {
      case '{': return parse_object(out, depth);
      case '[': return parse_array(out, depth);
      case '"': {
        std::string s;
        if (!parse_string(&s)) return false;
        *out = Value::str(std::move(s));
        return true;
      }
      case 't': return parse_lit(out, "true", Value::boolean(true));
      case 'f': return parse_lit(out, "false", Value::boolean(false));
      case 'n': return parse_lit(out, "null", Value::null());
      default: return parse_number(out);
    }
  }

  bool parse_lit(Value* out, const char* lit, Value v) {
    const size_t len = std::strlen(lit);
    if (s_.compare(pos_, len, lit) != 0) {
      fail_str("bad literal at " + std::to_string(pos_));
      return false;
    }
    pos_ += len;
    *out = v;
    return true;
  }

  bool parse_number(Value* out) {
    const size_t start = pos_;
    if (pos_ < s_.size() && s_[pos_] == '-') ++pos_;
    bool digits = false;
    while (pos_ < s_.size() && s_[pos_] >= '0' && s_[pos_] <= '9') { ++pos_; digits = true; }
    if (!digits) { fail_str("bad number at " + std::to_string(start)); return false; }
    // 严格 JSON：前导零禁止（"01" 违约；"0"、"0.5"、"0e1" 合法）。
    if (pos_ - start >= 2 && s_[start] == '0') {
      fail_str("leading zero at " + std::to_string(start));
      return false;
    }
    if (pos_ - start >= 3 && s_[start] == '-' && s_[start + 1] == '0' &&
        s_[start + 2] != '.' && s_[start + 2] != 'e' && s_[start + 2] != 'E') {
      fail_str("leading zero at " + std::to_string(start));
      return false;
    }
    bool integral = true;
    if (pos_ < s_.size() && s_[pos_] == '.') {
      integral = false;
      ++pos_;
      bool frac = false;
      while (pos_ < s_.size() && s_[pos_] >= '0' && s_[pos_] <= '9') { ++pos_; frac = true; }
      if (!frac) { fail_str("bad fraction at " + std::to_string(start)); return false; }
    }
    if (pos_ < s_.size() && (s_[pos_] == 'e' || s_[pos_] == 'E')) {
      integral = false;
      ++pos_;
      if (pos_ < s_.size() && (s_[pos_] == '+' || s_[pos_] == '-')) ++pos_;
      bool exp = false;
      while (pos_ < s_.size() && s_[pos_] >= '0' && s_[pos_] <= '9') { ++pos_; exp = true; }
      if (!exp) { fail_str("bad exponent at " + std::to_string(start)); return false; }
    }
    if (!digits) { fail_str("bad number at " + std::to_string(start)); return false; }
    const std::string text = s_.substr(start, pos_ - start);
    const double probe = std::strtod(text.c_str(), nullptr);
    if (integral) {
      if (probe >= -9.2233720368547758e18 && probe <= 9.2233720368547758e18) {
        const long long ll = std::strtoll(text.c_str(), nullptr, 10);
        // 精度无损判定：格式化回读与原文一致才当 Int，否则退 Double。
        char back[32];
        std::snprintf(back, sizeof(back), "%lld", ll);
        if (std::string(back) == text) { *out = Value::integer(ll); return true; }
      }
      *out = Value::number(probe);
      return true;
    }
    *out = Value::number(probe);
    return true;
  }

  bool parse_string(std::string* out) {
    ++pos_;  // 开引号
    std::string s;
    while (true) {
      if (pos_ >= s_.size()) { fail_str("unterminated string"); return false; }
      const unsigned char c = static_cast<unsigned char>(s_[pos_]);
      if (c == '"') { ++pos_; *out = std::move(s); return true; }
      if (c < 0x20) { fail_str("raw control char in string at " + std::to_string(pos_)); return false; }
      if (c != '\\') { s.push_back(static_cast<char>(c)); ++pos_; continue; }
      ++pos_;
      if (pos_ >= s_.size()) { fail_str("bad escape at end"); return false; }
      const char e = s_[pos_++];
      switch (e) {
        case '"': s.push_back('"'); break;
        case '\\': s.push_back('\\'); break;
        case '/': s.push_back('/'); break;
        case 'b': s.push_back('\b'); break;
        case 'f': s.push_back('\f'); break;
        case 'n': s.push_back('\n'); break;
        case 'r': s.push_back('\r'); break;
        case 't': s.push_back('\t'); break;
        case 'u': {
          uint32_t cp = 0;
          if (!parse_hex4(&cp)) return false;
          if (cp >= 0xD800 && cp <= 0xDBFF) {
            // 高代理：必须紧跟 \uXXXX 低代理。
            if (pos_ + 1 < s_.size() && s_[pos_] == '\\' && s_[pos_ + 1] == 'u') {
              pos_ += 2;
              uint32_t lo = 0;
              if (!parse_hex4(&lo)) return false;
              if (lo < 0xDC00 || lo > 0xDFFF) {
                fail_str("bad low surrogate at " + std::to_string(pos_));
                return false;
              }
              cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
            } else {
              fail_str("lone high surrogate at " + std::to_string(pos_));
              return false;
            }
          } else if (cp >= 0xDC00 && cp <= 0xDFFF) {
            fail_str("lone low surrogate at " + std::to_string(pos_));
            return false;
          }
          append_utf8(s, cp);
          break;
        }
        default:
          fail_str("bad escape char at " + std::to_string(pos_));
          return false;
      }
    }
  }

  bool parse_hex4(uint32_t* out) {
    if (pos_ + 4 > s_.size()) { fail_str("bad \\u at end"); return false; }
    uint32_t v = 0;
    for (int i = 0; i < 4; ++i) {
      const char h = s_[pos_ + i];
      v <<= 4;
      if (h >= '0' && h <= '9') v |= static_cast<uint32_t>(h - '0');
      else if (h >= 'a' && h <= 'f') v |= static_cast<uint32_t>(h - 'a' + 10);
      else if (h >= 'A' && h <= 'F') v |= static_cast<uint32_t>(h - 'A' + 10);
      else { fail_str("bad hex digit at " + std::to_string(pos_ + i)); return false; }
    }
    pos_ += 4;
    *out = v;
    return true;
  }

  bool parse_array(Value* out, int depth) {
    ++pos_;
    std::vector<Value> items;
    skip_ws();
    if (pos_ < s_.size() && s_[pos_] == ']') { ++pos_; *out = Value::array(std::move(items)); return true; }
    while (true) {
      skip_ws();
      Value item;
      if (!parse_value(&item, depth + 1)) return false;
      items.push_back(std::move(item));
      skip_ws();
      if (pos_ >= s_.size()) { fail_str("unterminated array"); return false; }
      if (s_[pos_] == ',') { ++pos_; continue; }
      if (s_[pos_] == ']') { ++pos_; *out = Value::array(std::move(items)); return true; }
      fail_str("bad array char at " + std::to_string(pos_));
      return false;
    }
  }

  bool parse_object(Value* out, int depth) {
    ++pos_;
    std::map<std::string, Value> members;
    skip_ws();
    if (pos_ < s_.size() && s_[pos_] == '}') { ++pos_; *out = Value::object(std::move(members)); return true; }
    while (true) {
      skip_ws();
      if (pos_ >= s_.size() || s_[pos_] != '"') {
        fail_str("object key expected at " + std::to_string(pos_));
        return false;
      }
      std::string key;
      if (!parse_string(&key)) return false;
      skip_ws();
      if (pos_ >= s_.size() || s_[pos_] != ':') {
        fail_str("':' expected at " + std::to_string(pos_));
        return false;
      }
      ++pos_;
      skip_ws();
      Value val;
      if (!parse_value(&val, depth + 1)) return false;
      members[key] = std::move(val);
      skip_ws();
      if (pos_ >= s_.size()) { fail_str("unterminated object"); return false; }
      if (s_[pos_] == ',') { ++pos_; continue; }
      if (s_[pos_] == '}') { ++pos_; *out = Value::object(std::move(members)); return true; }
      fail_str("bad object char at " + std::to_string(pos_));
      return false;
    }
  }

  const std::string& s_;
  size_t pos_ = 0;
  std::string err_;
};

void dumps_string(const std::string& s, std::string* out) {
  out->push_back('"');
  for (const unsigned char c : s) {
    switch (c) {
      case '"': out->append("\\\""); break;
      case '\\': out->append("\\\\"); break;
      case '\b': out->append("\\b"); break;
      case '\f': out->append("\\f"); break;
      case '\n': out->append("\\n"); break;
      case '\r': out->append("\\r"); break;
      case '\t': out->append("\\t"); break;
      default:
        if (c < 0x20) {
          char buf[8];
          std::snprintf(buf, sizeof(buf), "\\u%04x", c);
          out->append(buf);
        } else {
          out->push_back(static_cast<char>(c));
        }
    }
  }
  out->push_back('"');
}

void dumps_value(const Value& v, std::string* out) {
  switch (v.type()) {
    case Value::Type::Null: out->append("null"); break;
    case Value::Type::Bool: out->append(v.as_bool() ? "true" : "false"); break;
    case Value::Type::Int: {
      char buf[32];
      std::snprintf(buf, sizeof(buf), "%lld", static_cast<long long>(v.as_int()));
      out->append(buf);
      break;
    }
    case Value::Type::Double: {
      const double d = v.as_double();
      if (std::isfinite(d)) {
        char buf[40];
        std::snprintf(buf, sizeof(buf), "%.17g", d);
        out->append(buf);
      } else {
        out->append("null");  // JSON 无 NaN/Inf
      }
      break;
    }
    case Value::Type::String: dumps_string(v.as_string(), out); break;
    case Value::Type::Array: {
      out->push_back('[');
      bool first = true;
      for (const Value& item : v.as_array()) {
        if (!first) out->push_back(',');
        first = false;
        dumps_value(item, out);
      }
      out->push_back(']');
      break;
    }
    case Value::Type::Object: {
      out->push_back('{');
      bool first = true;
      for (const auto& kv : v.as_object()) {
        if (!first) out->push_back(',');
        first = false;
        dumps_string(kv.first, out);
        out->push_back(':');
        dumps_value(kv.second, out);
      }
      out->push_back('}');
      break;
    }
  }
}

}  // namespace

const Value& Value::at(const std::string& key) const {
  const auto it = obj_.find(key);
  return it == obj_.end() ? kNullValue : it->second;
}

bool parse(const std::string& utf8, Value* out, std::string* err) {
  size_t bad_at = 0;
  if (!valid_utf8(utf8, &bad_at)) {
    *err = "invalid UTF-8 at byte " + std::to_string(bad_at);
    return false;
  }
  Parser p(utf8);
  return p.parse(out, err);
}

std::string dumps(const Value& v) {
  std::string out;
  dumps_value(v, &out);
  return out;
}

}  // namespace vocalis::json
