// 最小严格 JSON：IPC v1 信封的唯一序列化格式（docs/ipc_protocol.md §2）。
// 自研无第三方依赖；与 Python json.dumps(ensure_ascii=False,
// separators=(",",":")) 逐字节兼容（本仓 M0 互操作钉验证）。
#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <utility>
#include <vector>

namespace vocalis::json {

class Value {
 public:
  enum class Type { Null, Bool, Int, Double, String, Array, Object };
  using Array = std::vector<Value>;
  using Object = std::map<std::string, Value>;

  Value() : type_(Type::Null) {}
  static Value null() { return Value(); }
  static Value boolean(bool b) { Value v; v.type_ = Type::Bool; v.bool_ = b; return v; }
  static Value integer(int64_t i) { Value v; v.type_ = Type::Int; v.int_ = i; return v; }
  static Value number(double d) { Value v; v.type_ = Type::Double; v.double_ = d; return v; }
  static Value str(std::string s) { Value v; v.type_ = Type::String; v.str_ = std::move(s); return v; }
  static Value array(Array items) { Value v; v.type_ = Type::Array; v.arr_ = std::move(items); return v; }
  static Value object(Object members) {
    Value v; v.type_ = Type::Object; v.obj_ = std::move(members); return v;
  }

  Type type() const { return type_; }
  bool is_null() const { return type_ == Type::Null; }
  bool is_bool() const { return type_ == Type::Bool; }
  bool is_int() const { return type_ == Type::Int; }
  bool is_double() const { return type_ == Type::Double; }
  bool is_number() const { return type_ == Type::Int || type_ == Type::Double; }
  bool is_string() const { return type_ == Type::String; }
  bool is_array() const { return type_ == Type::Array; }
  bool is_object() const { return type_ == Type::Object; }

  bool as_bool() const { return bool_; }
  int64_t as_int() const { return int_; }
  double as_double() const { return type_ == Type::Int ? static_cast<double>(int_) : double_; }
  const std::string& as_string() const { return str_; }
  const Array& as_array() const { return arr_; }
  const Object& as_object() const { return obj_; }

  // object 便捷访问：无该键或类型不符返回 null Value。
  const Value& at(const std::string& key) const;

  // 便捷写（object 内部 map 直接暴露 const 引用供逐键填充）。
  Object& members() { return obj_; }

 private:
  Type type_;
  bool bool_ = false;
  int64_t int_ = 0;
  double double_ = 0.0;
  std::string str_;
  std::vector<Value> arr_;
  std::map<std::string, Value> obj_;
};

// 严格解析：拒绝尾随垃圾、裸控制字符、非法转义、坏 UTF-8、深度超限（64）。
// 成功返回 true 并填充 out；失败返回 false 并给 err（含偏移）。
bool parse(const std::string& utf8, Value* out, std::string* err);

// 紧凑序列化：键序 = map 升序（Python dict 保序不参与对比，互操作测试
// 只做解析等价，不做文本等价）。控制字符转义，非 ASCII 原样输出 UTF-8。
std::string dumps(const Value& v);

}  // namespace vocalis::json
