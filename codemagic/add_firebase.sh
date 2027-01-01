#!/bin/bash
# Puts this app's GoogleService-Info.plist into the iPhone build. The repository is public, so the file is kept in a
# Codemagic variable (base64) instead. Run from the app's folder: add_firebase.sh "<base64 of the plist>"
set -euo pipefail

value="${1:-}"
if [ -z "$value" ]; then
  echo "No Firebase file given: this build gets no phone notifications."
  exit 0
fi

# decoded aside first, so a wrong value never replaces a file already there
new=$(mktemp)
echo "$value" | base64 --decode > "$new"

# the other app's file would build fine and then never receive anything
bundle=$(grep -A1 '<key>BUNDLE_ID</key>' "$new" | sed -n 's:.*<string>\(.*\)</string>.*:\1:p' || true)
if [ -z "$bundle" ] || ! grep -q "PRODUCT_BUNDLE_IDENTIFIER = $bundle;" ios/Runner.xcodeproj/project.pbxproj; then
  echo "This Firebase file is not for this app (its bundle ID is '$bundle')."
  exit 1
fi
cp "$new" ios/Runner/GoogleService-Info.plist

# Xcode only ships files the project lists. Added here, not in the repository, so builds without the file still work.
ruby -e '
require "xcodeproj"
project = Xcodeproj::Project.open("ios/Runner.xcodeproj")
runner = project.targets.find { |t| t.name == "Runner" }
group = project.main_group.find_subpath("Runner", false)
unless runner.resources_build_phase.files_references.any? { |f| f.path.to_s.end_with?("GoogleService-Info.plist") }
  runner.resources_build_phase.add_file_reference(group.new_file("GoogleService-Info.plist"))
  project.save
end
'
echo "Firebase file added for $bundle."
