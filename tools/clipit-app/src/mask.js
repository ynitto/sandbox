"use strict";

function isCardNumber(text) {
  const digits = text.replace(/\D/g, "");
  if (digits.length < 13 || digits.length > 16) return false;
  let sum = 0;
  for (const [index, digit] of [...digits].reverse().entries()) {
    const value = Number(digit) * (index % 2 + 1);
    sum += value > 9 ? value - 9 : value;
  }
  return sum % 10 === 0;
}

const isPhoneNumber = (text) => {
  const digits = text.replace(/^\+81[- ]?\(?0?\)?/, "0").replace(/\D/g, "");
  return digits.length === 10 || digits.length === 11;
};

// "Basic" is followed by "user:password" in Base64.
const isCredentials = (text) => Buffer.from(text, "base64").toString("latin1").includes(":");

// A quoted value ends at its closing quote; without one, at a space or a separator.
// A name counts in any case after a non-letter ("DB_PASSWORD"), or with a capital inside camelCase ("accessToken"),
// but not inside another word ("mytoken").
const anyCase = (word) => word.replace(/[a-z]/g, (letter) => `[${letter}${letter.toUpperCase()}]`);
const ASSIGNMENT = new RegExp(
  String.raw`((?:(?<![A-Za-z])${anyCase("(?:password|passwd|pwd|secret|token|(?:api|access|secret)[_-]?key)")}` +
  String.raw`|(?<=[A-Za-z])(?:Pass[Ww]ord|Passwd|Pwd|Secret|Token|(?:Api|API|Access|Secret)[_-]?Key)|パスワード|暗証番号)["']?[ \t]{0,5}[:=：][ \t]{0,5}["']?)` +
  String.raw`((?<=(["']))(?!\[[^\s\]"']+\d\]\3)(?:(?!\3)[^\\\r\n]|\\.){4,1000}(?=\3)|[^\s"',;[][^\s"',;]{3,})`, "g");

// The last group, if any, is the part to hide. Order matters: an address inside a URL is not an e-mail address.
const RULES = [
  ["キー", /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g],
  ["キー", /(\b[a-z][a-z\d+.-]{0,20}:\/\/[^\s:/@]{1,200}:)([^\s/@]{1,200})(?=@)/gi],
  ["キー", /(?<![\w-])(?:sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|xox[abeprs]-[\w-]{10,}|A(?:KIA|SIA)[A-Z\d]{16}|AIza[\w-]{30,}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*)/g],
  ["キー", /(\bBearer[ ]+)([\w.~+/=-]{12,})/gi],
  ["キー", /(\bAuthorization["']?[ \t]{0,5}[:=][ \t]{0,5}["']?Basic[ ]+)([\w+/=-]{4,})/gi, isCredentials],
  ["キー", ASSIGNMENT],
  ["メール", /(?<![\w.+-])[\w.+-]{1,64}@[A-Za-z\d-]{1,63}(?:\.[A-Za-z\d-]{1,63}){1,8}/g],
  ["カード", /(?<![\d-])\d(?:[ -]?\d){12,15}(?![\d-])/g, isCardNumber],
  ["電話", /(?<![\w-])(?:\+81[- ]?(?:\(0\))?\d{1,4}|\(?0\d{1,4}\)?)[- ]?\d{1,4}[- ]\d{3,4}(?![\w-])|(?<![\w-])0[789]0\d{8}(?![\w-])/g, isPhoneNumber],
];

// The same value always gets the same name, so that the text still makes sense to the reader.
// ponytail: known shapes only; names and addresses need a dictionary.
function maskSecrets(text) {
  const names = new Map();
  const counts = {};
  for (const [label, pattern, accepts = () => true] of RULES) {
    text = text.replace(pattern, (match, prefix, secret) => {
      // Without groups, the second argument is the position of the match.
      const hasPrefix = typeof prefix === "string";
      const value = hasPrefix ? secret : match;
      if (!accepts(value)) return match;
      if (!names.has(value)) names.set(value, `[${label}${counts[label] = (counts[label] ?? 0) + 1}]`);
      return (hasPrefix ? prefix : "") + names.get(value);
    });
  }
  return text;
}

// Only the first word counts, so that a quoted sentence such as "enter 8 letters" is not a key.
const looksLikeKey = (secret) => {
  const [word] = secret.split(/[\s"',;]/);
  return word.length >= 4 && /\d/.test(word) && !/[()[\]{}$]/.test(word);
};

// Stricter than masking: a mark on ordinary code such as "password: string" would soon be ignored.
function hasSecret(text) {
  return RULES.some(([label, pattern, accepts = () => true]) => (label === "キー" || label === "カード") &&
    [...text.matchAll(pattern)].some(([match, , secret]) =>
      pattern === ASSIGNMENT ? looksLikeKey(secret) : accepts(secret ?? match)));
}

module.exports = { maskSecrets, hasSecret };
