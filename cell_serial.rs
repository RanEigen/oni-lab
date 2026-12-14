// Independent serial replay of the synthetic v15 / ONICELL2 workload.
use std::{env, fs, io::{self, Write}};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn word(bytes: &[u8], offset: usize) -> u32 {
    u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap())
}

// section (bytes per cell before this array), stride, word offset, JSON field type
const FIELDS: [(&str, usize, usize, usize, &str); 9] = [
    ("element_hash", 0, 16, 0, "int"), ("temperature", 0, 16, 4, "f32bits"),
    ("mass", 0, 16, 8, "f32bits"), ("radiation", 0, 16, 12, "f32bits"),
    ("disease_hash", 16, 8, 0, "int"), ("disease_count", 16, 8, 4, "int"),
    ("wall_element", 24, 12, 0, "int"), ("wall_mass", 24, 12, 4, "f32bits"),
    ("wall_temperature", 24, 12, 8, "f32bits"),
];

#[derive(Clone, Copy)]
struct Update { x: usize, y: usize, bits: u32 }

struct Grid { width: usize, height: usize, cells: Vec<u8> }

impl Grid {
    fn load(path: &str) -> Result<Self> {
        let mut bytes = fs::read(path)?;
        if bytes.len() < 29 || &bytes[..8] != b"SIMSAVE\0" || word(&bytes, 8) != 15 {
            return Err("expected SIMSAVE v15".into());
        }
        let width = word(&bytes, 12) as usize;
        let height = word(&bytes, 16) as usize;
        if width == 0 || height == 0 ||
            width.checked_mul(height).and_then(|n| n.checked_mul(36)) != Some(bytes.len()-29) {
            return Err("invalid grid dimensions or length".into());
        }
        Ok(Self {width, height, cells: bytes.split_off(29)})
    }

    fn apply(&mut self, update: Update) -> Result<()> {
        if update.x >= self.width || update.y >= self.height { return Err("cell outside grid".into()); }
        let offset = (update.y * self.width + update.x) * 16 + 4;
        self.cells[offset..offset+4].copy_from_slice(&update.bits.to_le_bytes());
        Ok(())
    }

    fn header(&self, out: &mut impl Write, hash: &str) -> Result<()> {
        write!(out, "{{\"format\":\"oni-grid-v2\",\"source\":\"synthetic\",\"backend\":\"rust-serial\",")?;
        write!(out, "\"build\":\"SIMSAVE-v15\",\"case\":\"local-temperature-replay\",\"input_sha256\":\"{hash}\",")?;
        out.write_all(br#""events":{"temperature_write":{"x":"int","y":"int","temperature":"f32bits"}},"#)?;
        write!(out, "\"worlds\":{{\"padded\":[{},{}]}},\"fields\":{{", self.width, self.height)?;
        for (i, (name, _, _, _, kind)) in FIELDS.iter().enumerate() {
            if i > 0 { out.write_all(b",")?; }
            write!(out, "\"{name}\":\"{kind}\"")?;
        }
        out.write_all(b"}}\n")?;
        Ok(())
    }

    fn publish(&self, out: &mut impl Write, publication: usize, step: usize, events: &[Update]) -> Result<()> {
        write!(out, "{{\"publication\":{publication},\"step\":{step},\"events\":[")?;
        for (i, update) in events.iter().enumerate() {
            if i > 0 { out.write_all(b",")?; }
            write!(out, "{{\"type\":\"temperature_write\",\"payload\":{{\"x\":{},\"y\":{},\"temperature\":\"{:08x}\"}}}}",
                   update.x, update.y, update.bits)?;
        }
        out.write_all(br#"],"worlds":{"padded":{"#)?;
        let count = self.width*self.height;
        for (i, (name, section, stride, offset, kind)) in FIELDS.into_iter().enumerate() {
            if i > 0 { out.write_all(b",")?; }
            write!(out, "\"{name}\":[")?;
            for cell in 0..count {
                if cell > 0 { out.write_all(b",")?; }
                let bits = word(&self.cells, section*count + cell*stride + offset);
                if kind == "f32bits" { write!(out, "\"{bits:08x}\"")?; }
                else if name == "disease_count" { write!(out, "{}", bits as i32)?; }
                else { write!(out, "{bits}")?; }
            }
            out.write_all(b"]")?;
        }
        out.write_all(b"}}}\n")?;
        Ok(())
    }
}

fn crc32(bytes: &[u8]) -> u32 {
    let mut crc = u32::MAX;
    for &byte in bytes {
        crc ^= u32::from(byte);
        for _ in 0..8 { crc = (crc >> 1) ^ (0xedb88320 & 0u32.wrapping_sub(crc & 1)); }
    }
    !crc
}

fn replay(mut grid: Grid, session: &[u8], hash: &str, out: &mut impl Write) -> Result<()> {
    let mut data = session.strip_prefix(b"ONICELL2").ok_or("expected ONICELL2")?;
    grid.header(out, hash)?;
    let (mut sequence, mut step, mut publication) = (0usize, 0usize, 0usize);
    let mut pending = Vec::new();
    let mut events = Vec::new();
    loop {
        if data.len() < 28 || &data[..8] != b"ONIMSG01" { return Err("missing or truncated frame".into()); }
        let op = word(data, 8);
        let size = if op == 2 { 16 } else { 4 };
        let end = 20 + size;
        if word(data, 12) != 0 || word(data, 16) as usize != size || data.len() < end+4 ||
            word(data, 20) as usize != sequence || crc32(&data[8..end]) != word(data, end) {
            return Err(format!("invalid frame at sequence {sequence}").into());
        }
        match op {
            2 => pending.push(Update { x: word(data, 24) as usize, y: word(data, 28) as usize, bits: word(data, 32) }),
            3 => {
                for update in pending.drain(..) { grid.apply(update)?; events.push(update); }
                step += 1;
            }
            4 => {
                publication += 1;
                grid.publish(out, publication, step, &events)?;
                events.clear();
            }
            5 if data.len() == end+4 && publication > 0 && pending.is_empty() && events.is_empty() => {
                out.flush()?;
                return Ok(());
            }
            _ => return Err("unknown operation or invalid session end".into()),
        }
        sequence += 1;
        data = &data[end+4..];
    }
}

fn run() -> Result<()> {
    let args: Vec<_> = env::args().collect();
    if args.len() != 5 || args[1] != "replay-cell-session" {
        return Err("usage: cell-serial replay-cell-session SIMSAVE INPUT_SHA256 SESSION".into());
    }
    let hash = &args[3];
    if hash.len() != 64 || !hash.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) {
        return Err("invalid input hash".into());
    }
    replay(Grid::load(&args[2])?, &fs::read(&args[4])?, hash, &mut io::BufWriter::new(io::stdout().lock()))
}

fn main() {
    if let Err(error) = run() { eprintln!("{error}"); std::process::exit(2); }
}
