#!/bin/sh
# Creates the demo project for the ProjectDNA video: ./demo/setup-demo.sh ~/pdna-demo
set -eu
dir="${1:?usage: setup-demo.sh <new folder outside this repo>}"
[ -e "$dir" ] && { echo "$dir already exists"; exit 1; }
mkdir -p "$dir/scripts" "$dir/src/legacy" "$dir/src/new"
cd "$dir"
cat > CLAUDE.md <<'MD'
# Shop service

A small demo storefront: a legacy and a new checkout side by side.
MD
cat > Makefile <<'MK'
.PHONY: test deploy release
test:
	@./scripts/test.sh
deploy:
	@echo "deploying (no changelog entry!)"
release:
	@echo "changelog updated" && echo "deploying"
MK
cat > scripts/test.sh <<'SH'
#!/bin/sh
echo "setting up test database"; echo "8 passed"
SH
chmod +x scripts/test.sh
printf "def checkout(cart):\n    return sum(cart)\n" > src/legacy/checkout.py
printf "def checkout(cart):\n    return round(sum(cart), 2)\n" > src/new/checkout.py
git init -q
git add -A
git -c user.name="Demo Dev" -c user.email=dev@example.invalid commit -qm "demo shop"
git config user.name "Demo Dev"
echo "Demo project ready in $dir"
