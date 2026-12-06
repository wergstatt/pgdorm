//! RFC 5929 §4.1 `tls-server-end-point` channel binding digest from DER X.509 certificates.

use sha2::{Digest, Sha256, Sha384, Sha512};

/// DER-encoded OIDs for X.509 signature algorithms requiring SHA-384 or SHA-512 per RFC 5929 §4.1.
const OID_SHA384_WITH_RSA: &[u8] = &[0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x0c];
const OID_ECDSA_WITH_SHA384: &[u8] = &[0x2a, 0x86, 0x48, 0xce, 0x3d, 0x04, 0x03, 0x03];
const OID_SHA512_WITH_RSA: &[u8] = &[0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x0d];
const OID_ECDSA_WITH_SHA512: &[u8] = &[0x2a, 0x86, 0x48, 0xce, 0x3d, 0x04, 0x03, 0x04];

/// Parse a single DER TLV element, returning `(tag, value_slice, remainder)`.
fn der_read_tlv(input: &[u8]) -> Option<(u8, &[u8], &[u8])> {
    let (&tag, rest) = input.split_first()?;
    let (&len_byte, rest) = rest.split_first()?;
    let (len, rest) = if len_byte & 0x80 == 0 {
        (len_byte as usize, rest)
    } else {
        let num_bytes = (len_byte & 0x7f) as usize;
        if num_bytes == 0 || num_bytes > 4 || rest.len() < num_bytes {
            return None;
        }
        let mut len = 0usize;
        for &b in &rest[..num_bytes] {
            len = (len << 8) | (b as usize);
        }
        (len, &rest[num_bytes..])
    };
    if rest.len() < len {
        return None;
    }
    Some((tag, &rest[..len], &rest[len..]))
}

/// Extract the outer `Certificate.signatureAlgorithm.algorithm` OID bytes from an X.509 DER cert.
fn extract_cert_sig_alg_oid(cert_der: &[u8]) -> Option<&[u8]> {
    let (tag, cert_seq, _) = der_read_tlv(cert_der)?;
    if tag != 0x30 {
        return None;
    }
    // 1st element: tbsCertificate (SEQUENCE)
    let (_, _, after_tbs) = der_read_tlv(cert_seq)?;
    // 2nd element: signatureAlgorithm (AlgorithmIdentifier SEQUENCE)
    let (alg_tag, alg_seq, _) = der_read_tlv(after_tbs)?;
    if alg_tag != 0x30 {
        return None;
    }
    // 1st element of AlgorithmIdentifier: algorithm OBJECT IDENTIFIER (tag 0x06)
    let (oid_tag, oid_bytes, _) = der_read_tlv(alg_seq)?;
    if oid_tag != 0x06 {
        return None;
    }
    Some(oid_bytes)
}

/// Hash a DER-encoded X.509 certificate according to RFC 5929 §4.1 (`tls-server-end-point`).
/// Uses SHA-384 / SHA-512 when the certificate's own signature algorithm is SHA-384 / SHA-512,
/// and falls back to SHA-256 for SHA-256, MD5, SHA-1, EdDSA, and other algorithms.
pub(crate) fn tls_server_end_point_digest(cert_der: &[u8]) -> Vec<u8> {
    match extract_cert_sig_alg_oid(cert_der) {
        Some(OID_SHA384_WITH_RSA | OID_ECDSA_WITH_SHA384) => Sha384::digest(cert_der).to_vec(),
        Some(OID_SHA512_WITH_RSA | OID_ECDSA_WITH_SHA512) => Sha512::digest(cert_der).to_vec(),
        _ => Sha256::digest(cert_der).to_vec(),
    }
}

#[cfg(test)]
mod tests {
    use sha2::{Digest, Sha256, Sha384, Sha512};

    use super::{
        tls_server_end_point_digest, OID_ECDSA_WITH_SHA384, OID_ECDSA_WITH_SHA512,
        OID_SHA384_WITH_RSA, OID_SHA512_WITH_RSA,
    };

    fn synthetic_cert_with_oid(oid: &[u8]) -> Vec<u8> {
        let mut alg_seq = vec![0x06, oid.len() as u8];
        alg_seq.extend_from_slice(oid);
        let mut inner = vec![0x30, 0x02, 0x05, 0x00]; // tiny tbsCertificate SEQUENCE
        inner.push(0x30);
        inner.push(alg_seq.len() as u8);
        inner.extend_from_slice(&alg_seq);
        let mut cert = vec![0x30, inner.len() as u8];
        cert.extend_from_slice(&inner);
        cert
    }

    #[test]
    fn rfc5929_selects_hash_from_signature_algorithm_oid() {
        let sha384_rsa = synthetic_cert_with_oid(OID_SHA384_WITH_RSA);
        assert_eq!(
            tls_server_end_point_digest(&sha384_rsa),
            Sha384::digest(&sha384_rsa).to_vec()
        );

        let sha384_ecdsa = synthetic_cert_with_oid(OID_ECDSA_WITH_SHA384);
        assert_eq!(
            tls_server_end_point_digest(&sha384_ecdsa),
            Sha384::digest(&sha384_ecdsa).to_vec()
        );

        let sha512_rsa = synthetic_cert_with_oid(OID_SHA512_WITH_RSA);
        assert_eq!(
            tls_server_end_point_digest(&sha512_rsa),
            Sha512::digest(&sha512_rsa).to_vec()
        );

        let sha512_ecdsa = synthetic_cert_with_oid(OID_ECDSA_WITH_SHA512);
        assert_eq!(
            tls_server_end_point_digest(&sha512_ecdsa),
            Sha512::digest(&sha512_ecdsa).to_vec()
        );

        // SHA-1 / SHA-256 / Ed25519 fall back to SHA-256 per RFC 5929 §4.1
        let sha1_oid = &[0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x05];
        let sha1_cert = synthetic_cert_with_oid(sha1_oid);
        assert_eq!(
            tls_server_end_point_digest(&sha1_cert),
            Sha256::digest(&sha1_cert).to_vec()
        );
    }
}
