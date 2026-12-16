use sha2::{Digest, Sha256};
use std::{fs, io, path::Path};

/// The release stage copies these text files directly. Git exports can use LF or CRLF.
pub fn source_digest(path: &Path) -> io::Result<[u8; 32]> {
    let bytes = fs::read(path)?;
    let mut hash = Sha256::new();
    for line in bytes.split_inclusive(|b| *b == b'\n') {
        if let Some(body) = line.strip_suffix(b"\r\n") {
            hash.update(body);
            hash.update(b"\n");
        } else {
            hash.update(line);
        }
    }
    Ok(hash.finalize().into())
}
