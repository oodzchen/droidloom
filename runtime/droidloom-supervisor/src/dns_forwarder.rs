//! Host-side DNS forwarder for the cell's Wi-Fi gateway.
//!
//! Android queries the gateway IPv4 address (`host_ipv4:53`) over UDP or TCP;
//! this module forwards each DNS message to the host's configured resolvers
//! from `/etc/resolv.conf` (including local stub resolvers such as
//! `127.0.0.53`). Because the cell talks to its private gateway rather than
//! hardcoded public resolvers, Android inherits the host's active DNS policy
//! across Wi-Fi, VPN, and corporate networks without triggering opportunistic
//! DNS-over-HTTPS upgrades against `8.8.8.8`.

use std::fs;
use std::io::{self, Read, Write};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, TcpListener, TcpStream, UdpSocket};
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::thread::{self, JoinHandle};
use std::time::Duration;

const DNS_PORT: u16 = 53;
const DNS_HEADER_LEN: usize = 12;
const MAX_UDP_DNS_LEN: usize = 4096;
const MAX_IN_FLIGHT: usize = 64;
const UDP_POLL_INTERVAL: Duration = Duration::from_millis(200);
const TCP_POLL_INTERVAL: Duration = Duration::from_millis(25);
const UPSTREAM_UDP_TIMEOUT: Duration = Duration::from_secs(2);
const UPSTREAM_TCP_TIMEOUT: Duration = Duration::from_secs(3);
const CLIENT_TCP_TIMEOUT: Duration = Duration::from_secs(3);
const RESOLV_CONF_PATH: &str = "/etc/resolv.conf";
const FALLBACK_UPSTREAMS: [IpAddr; 2] = [
    IpAddr::V4(Ipv4Addr::new(1, 1, 1, 1)),
    IpAddr::V4(Ipv4Addr::new(8, 8, 8, 8)),
];

#[derive(Clone, Debug)]
enum UpstreamSource {
    ResolvConf {
        path: PathBuf,
        excluded_ip: IpAddr,
    },
    #[cfg(test)]
    Fixed(Vec<SocketAddr>),
}

impl UpstreamSource {
    fn resolve(&self) -> Vec<SocketAddr> {
        match self {
            Self::ResolvConf { path, excluded_ip } => {
                let parsed = fs::read_to_string(path)
                    .ok()
                    .map(|content| parse_resolv_conf(&content, *excluded_ip))
                    .unwrap_or_default();
                if parsed.is_empty() {
                    FALLBACK_UPSTREAMS
                        .into_iter()
                        .map(|ip| SocketAddr::new(ip, DNS_PORT))
                        .collect()
                } else {
                    parsed
                        .into_iter()
                        .map(|ip| SocketAddr::new(ip, DNS_PORT))
                        .collect()
                }
            }
            #[cfg(test)]
            Self::Fixed(list) => list.clone(),
        }
    }
}

/// Answers UDP and TCP DNS queries on the cell's host gateway until dropped.
pub(crate) struct DnsForwarder {
    stop: Arc<AtomicBool>,
    udp_wake_addr: SocketAddr,
    udp_thread: Option<JoinHandle<()>>,
    tcp_thread: Option<JoinHandle<()>>,
}

impl DnsForwarder {
    /// Start forwarding UDP and TCP DNS on `bind_ip:53` using `/etc/resolv.conf`.
    pub(crate) fn start(bind_ip: Ipv4Addr) -> io::Result<Self> {
        let bind_addr = SocketAddr::new(IpAddr::V4(bind_ip), DNS_PORT);
        let source = UpstreamSource::ResolvConf {
            path: PathBuf::from(RESOLV_CONF_PATH),
            excluded_ip: IpAddr::V4(bind_ip),
        };
        Self::start_with_source(bind_addr, bind_addr, source)
    }

    fn start_with_source(
        udp_bind: SocketAddr,
        tcp_bind: SocketAddr,
        upstreams: UpstreamSource,
    ) -> io::Result<Self> {
        let udp_socket = UdpSocket::bind(udp_bind)?;
        udp_socket.set_read_timeout(Some(UDP_POLL_INTERVAL))?;
        let udp_wake_addr = udp_socket.local_addr()?;

        let tcp_listener = TcpListener::bind(tcp_bind)?;
        tcp_listener.set_nonblocking(true)?;

        let stop = Arc::new(AtomicBool::new(false));
        let in_flight = Arc::new(AtomicUsize::new(0));

        let udp_stop = Arc::clone(&stop);
        let udp_in_flight = Arc::clone(&in_flight);
        let udp_upstreams = upstreams.clone();
        let udp_thread = thread::Builder::new()
            .name("droidloom-dns-udp".into())
            .spawn(move || serve_udp(&udp_socket, &udp_stop, &udp_in_flight, &udp_upstreams))?;

        let tcp_stop = Arc::clone(&stop);
        let tcp_in_flight = Arc::clone(&in_flight);
        let tcp_thread = match thread::Builder::new()
            .name("droidloom-dns-tcp".into())
            .spawn(move || serve_tcp(&tcp_listener, &tcp_stop, &tcp_in_flight, &upstreams))
        {
            Ok(handle) => handle,
            Err(error) => {
                stop.store(true, Ordering::Relaxed);
                wake_udp(udp_wake_addr);
                let _ = udp_thread.join();
                return Err(error);
            }
        };

        Ok(Self {
            stop,
            udp_wake_addr,
            udp_thread: Some(udp_thread),
            tcp_thread: Some(tcp_thread),
        })
    }

    #[cfg(test)]
    fn start_for_test(
        udp_bind: SocketAddr,
        tcp_bind: SocketAddr,
        upstreams: Vec<SocketAddr>,
    ) -> io::Result<(Self, SocketAddr, SocketAddr)> {
        let udp_socket = UdpSocket::bind(udp_bind)?;
        udp_socket.set_read_timeout(Some(UDP_POLL_INTERVAL))?;
        let udp_addr = udp_socket.local_addr()?;

        let tcp_listener = TcpListener::bind(tcp_bind)?;
        tcp_listener.set_nonblocking(true)?;
        let tcp_addr = tcp_listener.local_addr()?;

        let stop = Arc::new(AtomicBool::new(false));
        let in_flight = Arc::new(AtomicUsize::new(0));
        let source = UpstreamSource::Fixed(upstreams);

        let udp_stop = Arc::clone(&stop);
        let udp_in_flight = Arc::clone(&in_flight);
        let udp_source = source.clone();
        let udp_thread = thread::Builder::new()
            .name("droidloom-dns-udp-test".into())
            .spawn(move || serve_udp(&udp_socket, &udp_stop, &udp_in_flight, &udp_source))?;

        let tcp_stop = Arc::clone(&stop);
        let tcp_in_flight = Arc::clone(&in_flight);
        let tcp_thread = thread::Builder::new()
            .name("droidloom-dns-tcp-test".into())
            .spawn(move || serve_tcp(&tcp_listener, &tcp_stop, &tcp_in_flight, &source))?;

        Ok((
            Self {
                stop,
                udp_wake_addr: udp_addr,
                udp_thread: Some(udp_thread),
                tcp_thread: Some(tcp_thread),
            },
            udp_addr,
            tcp_addr,
        ))
    }
}

impl Drop for DnsForwarder {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        wake_udp(self.udp_wake_addr);
        if let Some(handle) = self.udp_thread.take() {
            let _ = handle.join();
        }
        if let Some(handle) = self.tcp_thread.take() {
            let _ = handle.join();
        }
    }
}

fn wake_udp(target: SocketAddr) {
    let bind_addr = match target {
        SocketAddr::V4(_) => SocketAddr::new(IpAddr::V4(Ipv4Addr::UNSPECIFIED), 0),
        SocketAddr::V6(_) => SocketAddr::new(IpAddr::V6(Ipv6Addr::UNSPECIFIED), 0),
    };
    if let Ok(socket) = UdpSocket::bind(bind_addr) {
        let _ = socket.send_to(&[], target);
    }
}

struct InFlightGuard {
    counter: Arc<AtomicUsize>,
}

impl InFlightGuard {
    fn try_acquire(counter: &Arc<AtomicUsize>) -> Option<Self> {
        let mut current = counter.load(Ordering::Relaxed);
        while current < MAX_IN_FLIGHT {
            match counter.compare_exchange_weak(
                current,
                current + 1,
                Ordering::AcqRel,
                Ordering::Relaxed,
            ) {
                Ok(_) => {
                    return Some(Self {
                        counter: Arc::clone(counter),
                    });
                }
                Err(observed) => current = observed,
            }
        }
        None
    }
}

impl Drop for InFlightGuard {
    fn drop(&mut self) {
        self.counter.fetch_sub(1, Ordering::AcqRel);
    }
}

fn serve_udp(
    socket: &UdpSocket,
    stop: &AtomicBool,
    in_flight: &Arc<AtomicUsize>,
    upstreams: &UpstreamSource,
) {
    let mut buffer = [0_u8; MAX_UDP_DNS_LEN];
    while !stop.load(Ordering::Relaxed) {
        let (len, peer) = match socket.recv_from(&mut buffer) {
            Ok(received) => received,
            Err(error)
                if matches!(
                    error.kind(),
                    io::ErrorKind::WouldBlock
                        | io::ErrorKind::TimedOut
                        | io::ErrorKind::Interrupted
                ) =>
            {
                continue;
            }
            Err(_) => break,
        };
        if stop.load(Ordering::Relaxed) || len < DNS_HEADER_LEN {
            continue;
        }
        let Some(guard) = InFlightGuard::try_acquire(in_flight) else {
            continue;
        };
        let Ok(reply_socket) = socket.try_clone() else {
            drop(guard);
            continue;
        };
        let query = buffer[..len].to_vec();
        let servers = upstreams.resolve();
        let _ = thread::Builder::new()
            .name("droidloom-dns-udp-req".into())
            .spawn(move || {
                let _guard = guard;
                if let Some(response) = forward_udp_query(&query, &servers) {
                    let _ = reply_socket.send_to(&response, peer);
                }
            });
    }
}

fn forward_udp_query(query: &[u8], upstreams: &[SocketAddr]) -> Option<Vec<u8>> {
    if query.len() < DNS_HEADER_LEN {
        return None;
    }
    let tx_id = [query[0], query[1]];
    let mut response = vec![0_u8; MAX_UDP_DNS_LEN];

    for &upstream in upstreams {
        let bind_addr = match upstream {
            SocketAddr::V4(_) => SocketAddr::new(IpAddr::V4(Ipv4Addr::UNSPECIFIED), 0),
            SocketAddr::V6(_) => SocketAddr::new(IpAddr::V6(Ipv6Addr::UNSPECIFIED), 0),
        };
        let Ok(socket) = UdpSocket::bind(bind_addr) else {
            continue;
        };
        if socket.set_read_timeout(Some(UPSTREAM_UDP_TIMEOUT)).is_err()
            || socket.set_write_timeout(Some(UPSTREAM_UDP_TIMEOUT)).is_err()
            || socket.connect(upstream).is_err()
            || socket.send(query).is_err()
        {
            continue;
        }
        match socket.recv(&mut response) {
            Ok(len) if len >= DNS_HEADER_LEN && response[0] == tx_id[0] && response[1] == tx_id[1] => {
                response.truncate(len);
                return Some(response);
            }
            _ => {}
        }
    }
    None
}

fn serve_tcp(
    listener: &TcpListener,
    stop: &AtomicBool,
    in_flight: &Arc<AtomicUsize>,
    upstreams: &UpstreamSource,
) {
    while !stop.load(Ordering::Relaxed) {
        let (stream, _) = match listener.accept() {
            Ok(accepted) => accepted,
            Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                thread::sleep(TCP_POLL_INTERVAL);
                continue;
            }
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        };
        if stop.load(Ordering::Relaxed) {
            break;
        }
        let Some(guard) = InFlightGuard::try_acquire(in_flight) else {
            continue;
        };
        let servers = upstreams.resolve();
        let _ = thread::Builder::new()
            .name("droidloom-dns-tcp-req".into())
            .spawn(move || {
                let _guard = guard;
                handle_tcp_client(stream, &servers);
            });
    }
}

fn handle_tcp_client(mut client: TcpStream, upstreams: &[SocketAddr]) {
    if client.set_nonblocking(false).is_err()
        || client.set_read_timeout(Some(CLIENT_TCP_TIMEOUT)).is_err()
        || client.set_write_timeout(Some(CLIENT_TCP_TIMEOUT)).is_err()
    {
        return;
    }

    let mut len_buf = [0_u8; 2];
    if client.read_exact(&mut len_buf).is_err() {
        return;
    }
    let query_len = usize::from(u16::from_be_bytes(len_buf));
    if query_len < DNS_HEADER_LEN {
        return;
    }
    let mut query = vec![0_u8; query_len];
    if client.read_exact(&mut query).is_err() {
        return;
    }

    if let Some(response) = forward_tcp_query(&query, upstreams)
        && let Ok(resp_len) = u16::try_from(response.len())
        && client.write_all(&resp_len.to_be_bytes()).is_ok()
    {
        let _ = client.write_all(&response);
    }
}

fn forward_tcp_query(query: &[u8], upstreams: &[SocketAddr]) -> Option<Vec<u8>> {
    if query.len() < DNS_HEADER_LEN {
        return None;
    }
    let Ok(query_len) = u16::try_from(query.len()) else {
        return None;
    };
    let tx_id = [query[0], query[1]];

    for &upstream in upstreams {
        let Ok(mut stream) = TcpStream::connect_timeout(&upstream, UPSTREAM_TCP_TIMEOUT) else {
            continue;
        };
        if stream.set_read_timeout(Some(UPSTREAM_TCP_TIMEOUT)).is_err()
            || stream.set_write_timeout(Some(UPSTREAM_TCP_TIMEOUT)).is_err()
            || stream.write_all(&query_len.to_be_bytes()).is_err()
            || stream.write_all(query).is_err()
        {
            continue;
        }
        let mut resp_len_buf = [0_u8; 2];
        if stream.read_exact(&mut resp_len_buf).is_err() {
            continue;
        }
        let resp_len = usize::from(u16::from_be_bytes(resp_len_buf));
        if resp_len < DNS_HEADER_LEN {
            continue;
        }
        let mut response = vec![0_u8; resp_len];
        if stream.read_exact(&mut response).is_ok()
            && response[0] == tx_id[0]
            && response[1] == tx_id[1]
        {
            return Some(response);
        }
    }
    None
}

/// Parse `nameserver` entries from a `resolv.conf` body, excluding `excluded_ip`
/// and unspecified addresses to prevent forwarding loops.
fn parse_resolv_conf(content: &str, excluded_ip: IpAddr) -> Vec<IpAddr> {
    let mut servers = Vec::new();
    for raw_line in content.lines() {
        let line = raw_line
            .split(['#', ';'])
            .next()
            .unwrap_or_default()
            .trim();
        let mut parts = line.split_whitespace();
        if parts.next() != Some("nameserver") {
            continue;
        }
        let Some(token) = parts.next() else {
            continue;
        };
        let Ok(ip) = token.parse::<IpAddr>() else {
            continue;
        };
        if ip == excluded_ip || ip.is_unspecified() || servers.contains(&ip) {
            continue;
        }
        servers.push(ip);
    }
    servers
}

#[cfg(test)]
fn resolve_from_path(path: &std::path::Path, excluded_ip: IpAddr) -> Vec<SocketAddr> {
    UpstreamSource::ResolvConf {
        path: path.to_path_buf(),
        excluded_ip,
    }
    .resolve()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_dns_query(tx_id: [u8; 2]) -> Vec<u8> {
        let mut msg = vec![0_u8; 29];
        msg[0] = tx_id[0];
        msg[1] = tx_id[1];
        msg[2] = 0x01; // RD=1
        msg[5] = 0x01; // QDCOUNT=1
        msg
    }

    fn sample_dns_response(query: &[u8]) -> Vec<u8> {
        let mut resp = query.to_vec();
        resp[2] = 0x81; // QR=1, RD=1
        resp[3] = 0x80; // RA=1
        resp
    }

    #[test]
    fn parse_resolv_conf_extracts_unique_valid_servers_and_filters_loops() {
        let content = "\
# systemd-resolved stub
nameserver 127.0.0.53
nameserver 10.177.0.1 # gateway self - must be skipped
nameserver 0.0.0.0
nameserver ::
nameserver 192.168.1.1 ; inline comment
nameserver 127.0.0.53
nameserver 2001:4860:4860::8888
nameserver fe80::1%eth0
search example.local
";
        let servers = parse_resolv_conf(content, IpAddr::V4(Ipv4Addr::new(10, 177, 0, 1)));
        assert_eq!(
            servers,
            vec![
                IpAddr::V4(Ipv4Addr::new(127, 0, 0, 53)),
                IpAddr::V4(Ipv4Addr::new(192, 168, 1, 1)),
                IpAddr::V6("2001:4860:4860::8888".parse().unwrap()),
            ]
        );
    }

    #[test]
    fn missing_or_empty_resolv_conf_falls_back_to_public_resolvers() {
        let dir = tempfile::tempdir().unwrap();
        let empty = dir.path().join("empty.conf");
        fs::write(&empty, "# no nameservers\n").unwrap();
        let resolved = resolve_from_path(&empty, IpAddr::V4(Ipv4Addr::new(10, 177, 0, 1)));
        assert_eq!(
            resolved,
            vec![
                SocketAddr::new(IpAddr::V4(Ipv4Addr::new(1, 1, 1, 1)), 53),
                SocketAddr::new(IpAddr::V4(Ipv4Addr::new(8, 8, 8, 8)), 53),
            ]
        );
    }

    #[test]
    fn udp_and_tcp_queries_are_forwarded_to_upstream() {
        let mock_udp = UdpSocket::bind("127.0.0.1:0").unwrap();
        mock_udp.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
        let mock_udp_addr = mock_udp.local_addr().unwrap();

        let mock_tcp = TcpListener::bind("127.0.0.1:0").unwrap();
        let mock_tcp_addr = mock_tcp.local_addr().unwrap();

        let udp_server = thread::spawn(move || {
            let mut buf = [0_u8; 512];
            let (len, peer) = mock_udp.recv_from(&mut buf).unwrap();
            let resp = sample_dns_response(&buf[..len]);
            mock_udp.send_to(&resp, peer).unwrap();
        });

        let tcp_server = thread::spawn(move || {
            let (mut stream, _) = mock_tcp.accept().unwrap();
            stream.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
            let mut len_buf = [0_u8; 2];
            stream.read_exact(&mut len_buf).unwrap();
            let len = usize::from(u16::from_be_bytes(len_buf));
            let mut query = vec![0_u8; len];
            stream.read_exact(&mut query).unwrap();
            let resp = sample_dns_response(&query);
            let resp_len = u16::try_from(resp.len()).unwrap();
            stream.write_all(&resp_len.to_be_bytes()).unwrap();
            stream.write_all(&resp).unwrap();
        });

        let (forwarder, fwd_udp_addr, fwd_tcp_addr) = DnsForwarder::start_for_test(
            "127.0.0.1:0".parse().unwrap(),
            "127.0.0.1:0".parse().unwrap(),
            vec![mock_udp_addr, mock_tcp_addr],
        )
        .unwrap();

        // UDP roundtrip.
        let client_udp = UdpSocket::bind("127.0.0.1:0").unwrap();
        client_udp.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
        let udp_query = sample_dns_query([0xAB, 0xCD]);
        client_udp.send_to(&udp_query, fwd_udp_addr).unwrap();
        let mut udp_resp = [0_u8; 512];
        let udp_len = client_udp.recv(&mut udp_resp).unwrap();
        assert_eq!(&udp_resp[..udp_len], sample_dns_response(&udp_query).as_slice());

        // TCP roundtrip (second upstream accepts TCP).
        let mut client_tcp = TcpStream::connect(fwd_tcp_addr).unwrap();
        client_tcp.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
        let tcp_query = sample_dns_query([0x12, 0x34]);
        let qlen = u16::try_from(tcp_query.len()).unwrap();
        client_tcp.write_all(&qlen.to_be_bytes()).unwrap();
        client_tcp.write_all(&tcp_query).unwrap();
        let mut rlen_buf = [0_u8; 2];
        client_tcp.read_exact(&mut rlen_buf).unwrap();
        let rlen = usize::from(u16::from_be_bytes(rlen_buf));
        let mut tcp_resp = vec![0_u8; rlen];
        client_tcp.read_exact(&mut tcp_resp).unwrap();
        assert_eq!(tcp_resp, sample_dns_response(&tcp_query));

        drop(forwarder);
        udp_server.join().unwrap();
        tcp_server.join().unwrap();
    }
}
