#!/bin/sh
# mac 版の clipit-helper を helper/clipit-helper に作る（Xcode または Command Line Tools が必要）。
set -e
cd "$(dirname "$0")"
swiftc -O -swift-version 5 -o clipit-helper clipit_helper.swift
