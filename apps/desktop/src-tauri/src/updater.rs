//! Ed25519 + SHA-256 release update manifest verification.

use ed25519_dalek::{Signature, Verifier, VerifyingKey};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UpdateManifest {
    pub version: String,
    pub download_url: String,
    pub sha256_hex: String,
    pub signature_hex: String,
    pub release_notes: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UpdateVerifyError {
    MissingPublicKey,
    InvalidPublicKey(String),
    InvalidSignatureHex(String),
    InvalidSignatureLength(usize),
    SignatureMismatch,
    Sha256Mismatch { expected: String, actual: String },
}

impl std::fmt::Display for UpdateVerifyError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::MissingPublicKey => write!(f, "updater Ed25519 public key is not configured"),
            Self::InvalidPublicKey(e) => write!(f, "invalid Ed25519 public key: {e}"),
            Self::InvalidSignatureHex(e) => write!(f, "invalid signature hex: {e}"),
            Self::InvalidSignatureLength(n) => {
                write!(f, "invalid Ed25519 signature length: {n} bytes (expected 64)")
            }
            Self::SignatureMismatch => write!(f, "Ed25519 signature verification failed"),
            Self::Sha256Mismatch { expected, actual } => {
                write!(f, "SHA-256 mismatch: expected {expected}, got {actual}")
            }
        }
    }
}

impl std::error::Error for UpdateVerifyError {}

/// Compute lowercase hex SHA-256 digest of `bytes`.
pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    hex::encode(hasher.finalize())
}

/// Verify that `bytes` matches `expected_hex` (case-insensitive SHA-256).
pub fn verify_sha256(bytes: &[u8], expected_hex: &str) -> Result<String, UpdateVerifyError> {
    let actual = sha256_hex(bytes);
    let expected = expected_hex.trim().to_ascii_lowercase();
    if actual != expected {
        return Err(UpdateVerifyError::Sha256Mismatch { expected, actual });
    }
    Ok(actual)
}

/// Canonical message signed by the release pipeline for a manifest entry.
pub fn canonical_manifest_message(version: &str, artifact_sha256_hex: &str) -> Vec<u8> {
    format!(
        "boss-hosting-desktop:{}:{}",
        version.trim(),
        artifact_sha256_hex.trim().to_ascii_lowercase()
    )
    .into_bytes()
}

/// Verify an Ed25519 signature over `message` using a hex-encoded 32-byte public key.
pub fn verify_ed25519_signature(
    pubkey_hex: &str,
    message: &[u8],
    signature_hex: &str,
) -> Result<(), UpdateVerifyError> {
    let trimmed_pk = pubkey_hex.trim();
    if trimmed_pk.is_empty() {
        return Err(UpdateVerifyError::MissingPublicKey);
    }

    let pk_bytes =
        hex::decode(trimmed_pk).map_err(|e| UpdateVerifyError::InvalidPublicKey(e.to_string()))?;
    let pk_array: [u8; 32] = pk_bytes
        .try_into()
        .map_err(|v: Vec<u8>| UpdateVerifyError::InvalidPublicKey(format!("len {} != 32", v.len())))?;
    let verifying_key = VerifyingKey::from_bytes(&pk_array)
        .map_err(|e| UpdateVerifyError::InvalidPublicKey(e.to_string()))?;

    let sig_bytes = hex::decode(signature_hex.trim())
        .map_err(|e| UpdateVerifyError::InvalidSignatureHex(e.to_string()))?;
    let sig_array: [u8; 64] = sig_bytes
        .try_into()
        .map_err(|v: Vec<u8>| UpdateVerifyError::InvalidSignatureLength(v.len()))?;
    let signature = Signature::from_bytes(&sig_array);

    verifying_key
        .verify(message, &signature)
        .map_err(|_| UpdateVerifyError::SignatureMismatch)
}

/// Verify both the Ed25519 release manifest signature and the downloaded artifact SHA-256.
pub fn verify_release_artifact(
    pubkey_hex: &str,
    manifest: &UpdateManifest,
    artifact_bytes: &[u8],
) -> Result<(), UpdateVerifyError> {
    let actual_sha256 = verify_sha256(artifact_bytes, &manifest.sha256_hex)?;
    let message = canonical_manifest_message(&manifest.version, &actual_sha256);
    verify_ed25519_signature(pubkey_hex, &message, &manifest.signature_hex)
}

/// Known pre-reset archived v0.1.0 SHA-256 and cutoff timestamp.
/// Prevents v0.0.1+ builds from rolling back to the archived pre-reset v0.1.0 tag.
pub const LEGACY_PRE_RESET_SHA256: &str =
    "a78303fe2ade772d4c70b908d2e8fc888a6db82aff44284511793f62282062c5";
pub const NEW_EPOCH_CUTOFF_ISO: &str = "2026-12-11T04:00:00Z";

/// Parse a `major.minor.patch` semver tuple (ignoring optional leading `v` or prerelease suffix).
fn parse_semver_triple(raw: &str) -> Option<(u64, u64, u64)> {
    let core = raw.trim().trim_start_matches('v').split('-').next()?;
    let mut parts = core.split('.');
    let major = parts.next()?.parse().ok()?;
    let minor = parts.next()?.parse().ok()?;
    let patch = parts.next()?.parse().ok()?;
    Some((major, minor, patch))
}

/// Returns true if a release candidate belongs to the archived pre-reset v0.1.0 lineage
/// and must be ignored by v0.0.1+ clients to prevent accidental rollback.
pub fn is_legacy_pre_reset_release(
    candidate_version: &str,
    published_at: Option<&str>,
    sha256: Option<&str>,
    manifest_epoch: Option<u32>,
) -> bool {
    if let Some(hash) = sha256 {
        if hash.trim().eq_ignore_ascii_case(LEGACY_PRE_RESET_SHA256) {
            return true;
        }
    }
    if manifest_epoch.unwrap_or(0) >= 2 {
        return false;
    }
    if let Some(ts) = published_at.map(str::trim).filter(|s| !s.is_empty()) {
        if ts <= NEW_EPOCH_CUTOFF_ISO {
            return true;
        }
    }
    matches!(parse_semver_triple(candidate_version), Some((0, 1, 0)))
}

/// Compare two prerelease strings (e.g. `beta.1` < `beta.2` < `beta.10`).
fn compare_prerelease(a: &str, b: &str) -> std::cmp::Ordering {
    use std::cmp::Ordering;
    let mut parts_a = a.split('.');
    let mut parts_b = b.split('.');
    loop {
        match (parts_a.next(), parts_b.next()) {
            (None, None) => return Ordering::Equal,
            (None, Some(_)) => return Ordering::Less,
            (Some(_), None) => return Ordering::Greater,
            (Some(pa), Some(pb)) => {
                let ord = match (pa.parse::<u64>(), pb.parse::<u64>()) {
                    (Ok(na), Ok(nb)) => na.cmp(&nb),
                    (Ok(_), Err(_)) => Ordering::Less,
                    (Err(_), Ok(_)) => Ordering::Greater,
                    (Err(_), Err(_)) => pa.to_ascii_lowercase().cmp(&pb.to_ascii_lowercase()),
                };
                if ord != Ordering::Equal {
                    return ord;
                }
            }
        }
    }
}

/// Returns true if `candidate` is strictly newer than `current`.
pub fn is_newer_version(current: &str, candidate: &str) -> bool {
    match (parse_semver_triple(current), parse_semver_triple(candidate)) {
        (Some(cur), Some(cand)) => {
            if cand != cur {
                return cand > cur;
            }
            let cur_pre = current.trim().split_once('-').map(|(_, p)| p);
            let cand_pre = candidate.trim().split_once('-').map(|(_, p)| p);
            match (cur_pre, cand_pre) {
                (Some(_), None) => true,
                (None, Some(_)) | (None, None) => false,
                (Some(a), Some(b)) => compare_prerelease(a, b) == std::cmp::Ordering::Less,
            }
        }
        _ => false,
    }
}

/// Safe version comparison that also blocks rollback to legacy pre-reset v0.1.0 releases.
pub fn is_newer_version_safe(
    current: &str,
    candidate: &str,
    published_at: Option<&str>,
    sha256: Option<&str>,
    manifest_epoch: Option<u32>,
) -> bool {
    if is_legacy_pre_reset_release(candidate, published_at, sha256, manifest_epoch) {
        return false;
    }
    is_newer_version(current, candidate)
}

#[cfg(test)]
mod tests {
    use super::*;
    use ed25519_dalek::{Signer, SigningKey};

    fn test_keypair(seed_byte: u8) -> (SigningKey, String) {
        let signing = SigningKey::from_bytes(&[seed_byte; 32]);
        let pub_hex = hex::encode(signing.verifying_key().to_bytes());
        (signing, pub_hex)
    }

    #[test]
    fn test_verify_release_artifact_valid_and_tampered() {
        let (signing_key, pubkey_hex) = test_keypair(0x42);
        let payload = b"synthetic-installer-binary-payload-v0.2.0";
        let digest = sha256_hex(payload);
        let msg = canonical_manifest_message("0.2.0", &digest);
        let sig = signing_key.sign(&msg);

        let manifest = UpdateManifest {
            version: "0.2.0".to_string(),
            download_url: "https://github.com/agarcabin/boss-hosting-desktop/releases/download/v0.2.0/setup.exe".to_string(),
            sha256_hex: digest.to_uppercase(), // case-insensitive hex check
            signature_hex: hex::encode(sig.to_bytes()),
            release_notes: "Phase 1 release".to_string(),
        };

        assert!(verify_release_artifact(&pubkey_hex, &manifest, payload).is_ok());

        // Tampered payload fails SHA-256 check
        let tampered = b"synthetic-installer-binary-payload-TAMPERED";
        assert!(matches!(
            verify_release_artifact(&pubkey_hex, &manifest, tampered),
            Err(UpdateVerifyError::Sha256Mismatch { .. })
        ));

        // Wrong public key fails Ed25519 check
        let (_, other_pubkey) = test_keypair(0x99);
        assert_eq!(
            verify_release_artifact(&other_pubkey, &manifest, payload),
            Err(UpdateVerifyError::SignatureMismatch)
        );

        // Missing public key fails explicitly
        assert_eq!(
            verify_release_artifact("", &manifest, payload),
            Err(UpdateVerifyError::MissingPublicKey)
        );

        // Tampered version in manifest fails signature verification
        let mut altered_manifest = manifest.clone();
        altered_manifest.version = "0.2.1".to_string();
        assert_eq!(
            verify_release_artifact(&pubkey_hex, &altered_manifest, payload),
            Err(UpdateVerifyError::SignatureMismatch)
        );
    }

    #[test]
    fn test_is_newer_version() {
        assert!(is_newer_version("0.0.1", "0.0.2"));
        assert!(is_newer_version("0.0.1", "v0.0.2"));
        assert!(is_newer_version("0.0.1-beta.1", "0.0.1-beta.2"));
        assert!(is_newer_version("0.0.1-beta.2", "0.0.1-beta.10"));
        assert!(!is_newer_version("0.0.1-beta.2", "0.0.1-beta.1"));
        assert!(is_newer_version("0.0.2-beta.1", "0.0.2"));
        assert!(is_newer_version("0.9.9", "1.0.0"));
        assert!(!is_newer_version("0.0.1", "0.0.1"));
        assert!(!is_newer_version("0.0.2", "0.0.1"));
        assert!(!is_newer_version("0.0.1", "invalid"));
    }

    #[test]
    fn test_legacy_v010_rollback_blocked() {
        // Legacy pre-reset v0.1.0 must never be treated as an upgrade for v0.0.1
        assert!(!is_newer_version_safe(
            "0.0.1",
            "0.1.0",
            Some("2026-12-10T10:09:08Z"),
            Some(LEGACY_PRE_RESET_SHA256),
            None
        ));
        assert!(!is_newer_version_safe("0.0.1", "v0.1.0", None, None, None));
        // Genuine post-reset v0.0.2 passes
        assert!(is_newer_version_safe(
            "0.0.1",
            "0.0.2",
            Some("2026-12-12T10:00:00Z"),
            None,
            Some(2)
        ));
        // Future post-reset v0.1.0 explicitly marked epoch 2 passes
        assert!(is_newer_version_safe(
            "0.0.9",
            "0.1.0",
            Some("2027-01-15T10:00:00Z"),
            None,
            Some(2)
        ));
    }
}
