---
name: mobile-store-release
description: Prepare, build, submit, and verify AI MenuLens releases on Google Play, Apple App Store, and Amazon Appstore.
---

# AI MenuLens mobile releases

Use the current repository, its AGENTS.md files, and the user's current release authorization. Inspect the working tree and remote main without discarding unrelated work. Identify the exact source commit and changes since each store's live build. Verify the deployed backend supports the mobile features being released. Do not expose credentials in logs or include them in source archives.

Check each store's live version, build number, target devices, pending changes, agreements, release mode, and review status before making changes. Use the signed-in browser when no suitable connector is available. Review store-specific requirements and device compatibility, especially Google Play services on Fire OS. Derive release notes from the actual changes and populate the required localizations.

## Android

Build locally as required by frontend/AGENTS.md. Use frontend/scripts/build-android-aab.ps1 with APP_VERSION, ANDROID_VERSION_CODE, JAVA_HOME and ANDROID_HOME set for this release. Use a code higher than each store's existing code. The script uses the existing local credentials; never print or publish them. Confirm the package, version, target SDK, signature, and intended certificate before upload. Compare with the previous store artifact. Validate core flows, including a backend request, and test on the target device where available.

On Google Play, upload the AAB to the production release, fill release notes, inspect rollout percentage and the publishing overview, submit for review and verify the resulting state. With managed publishing, explicitly publish the approved change if the user authorized release. Verify the production release is available.

On Amazon, inspect the existing Fire OS release and target device selection. Replace the previous package in the upcoming version when preserving device coverage is intended. Verify the new version code, compatible devices, notes, and certification responses before submission. Google services may not exist on Fire OS; verify functionality and report untested compatibility. Submit and verify status, without inventing compliance declarations.

## iOS

Use EAS only with the explicit approval required by frontend/AGENTS.md. Set the actual release version in the build profile, use remote build-number incrementing, ensure local credentials and environment files are excluded from EAS uploads, and verify source commit and version in the build result. Submit the completed build to App Store Connect and verify processing. Create the version, select the matching build, fill What's New in every existing localization, review the existing review instructions and release mode, and submit the review. Confirm the actual review state, not just the upload or a queued submission. Apple agreements may require action by the account holder.

## Follow-up

Check the console state after each consequential action. Distinguish uploaded, processing, submitted, under review, approved, scheduled, and live. If asked to monitor without a schedule, follow progress in the current task. For requested scheduled monitoring use the app's automation tool, include a stopping condition, and verify creation. Report blockers, untested device behavior, artifact version, and links to the relevant console pages.
