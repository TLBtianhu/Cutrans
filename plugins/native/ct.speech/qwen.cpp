// Native MLX execution of the two pinned Qwen3 Speech checkpoints.
// Architecture adapted from mlx-audio 0.6.12, Copyright 2025 Prince Canuma
// and contributors, MIT (see LICENSE-mlx-audio). No model code is executed.
#include <mlx/mlx.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <mutex>
#include <numbers>
#include <bit>
#include <stdexcept>
#include <unordered_set>
#include <memory>

namespace {
namespace mx = mlx::core;
using mx::array;
using std::string;
using std::vector;
using Tokens = vector<uint32_t>;
// Scalar, restricted-domain adaptation of SLEEF 3.8 xcosf_u1, xlog10f and
// double-float arithmetic. Copyright Naoki Shibata and contributors 2010–2024.
// Boost Software License 1.0, see LICENSE-sleef. Torch on Apple Silicon uses
// these roundings. A single changed mel bin can move a timestamp by 80 ms.
struct Split {
    float hi, lo;

    Split add(Split y) const {
        const float sum = hi + y.hi;
        return {sum, ((hi - sum) + y.hi) + lo + y.lo};
    }

    Split mul(Split y) const {
        const float p = hi * y.hi;
        return {p, std::fma(hi, y.lo, std::fma(lo, y.hi, std::fma(hi, y.hi, -p)))};
    }
};

// d is a positive, normal mel magnitude, floored at 1e-10. Write d = m*2^e
// with 0.75 <= m < 1.5 and evaluate the odd series in (m-1)/(m+1).
float logSpectrum(float d) {
#pragma clang fp contract(off)
    const int e = (std::bit_cast<int>(d * (1.f / 0.75f)) >> 23) - 127;
    const float m = std::bit_cast<float>(std::bit_cast<int>(d) - e * (1 << 23));
    const float denom = 1 + m, reciprocal = 1 / denom;
    const float h = (m - 1) * reciprocal;
    const float rem = (1 - denom) + m;
    const float err = std::fma(-rem, reciprocal, std::fma(-denom, reciprocal, 1.f));
    const float l = std::fma(h, err, std::fma(reciprocal, m - 1, -h));
    const float xx = h * h;
    const float t = std::fma(std::fma(0.1314289868f, xx, 0.1735493541f), xx, 0.2895309627f);
    auto s = Split{0.30103001f, -1.432098889e-08f}.mul({float(e), 0});
    s = s.add(Split{h, l}.mul({0.868588984f, -2.170757285e-08f}));
    s = s.add({(xx * h) * t, 0});
    return s.hi + s.lo;
}

// The Hann window spans one period. Reduce to ±pi/2 and approximate sin.
float windowCos(float theta) {
#pragma clang fp contract(off)
    const int shift = theta < std::numbers::pi_v<float> ? 1 : 3;
    const double reduced = double(theta) - shift * (std::numbers::pi / 2);
    const float hi = ((theta - shift * (3.1414794921875f * 0.5f))
                       - shift * (0.0001131594181060791f * 0.5f))
                       - shift * (1.9841872589410059e-9f * 0.5f);
    const Split x{hi, float(reduced - hi)};
    const Split square = x.mul(x);
    const float p = std::fma(std::fma(2.608315980978659e-6f, square.hi, -0.00019810690719168633f),
                             square.hi, 0.00833307858556509f);
    const auto a = Split{-0.16666659712791443f, 0}.add({p * square.hi, 0});
    const auto s = Split{1, 0}.add(a.mul(square));
    const float v = std::fma(x.hi, s.hi, std::fma(x.lo, s.hi, x.hi * s.lo));
    return shift == 1 ? -v : v;
}

// Slaney-normalized triangular bands, 0–8 kHz, 400-point transform.
array filters() {
    double edges[130];
    const auto logarithmic = std::log(6.4) / 27;
    const auto top = 15 + std::log(8.) / logarithmic;
    for (int i = 0; i < 130; ++i) {
        const auto mel = top * i / 129;
        edges[i] = mel < 15 ? mel * (200. / 3) : 1000 * std::exp((mel - 15) * logarithmic);
    }
    vector<float> bank(201 * 128);
    for (int i = 0; i < 201; ++i) {
        const auto hz = i * 40.;
        for (int b = 0; b < 128; ++b) {
            const auto lo = edges[b], mid = edges[b + 1], hi = edges[b + 2];
            const auto weight = std::min((hz - lo) / (mid - lo), (hi - hz) / (hi - mid));
            bank[i * 128 + b] = std::max(0., weight) * 2 / (hi - lo);
        }
    }
    return array(bank.begin(), {201, 128});
}

// Reflection padding and a periodic Hann window. Drop the last frame as
// WhisperFeatureExtractor does, including on exact multiples of the hop.
array spectrogram(const float* pcm, int count, const array& bank) {
    const int frames = count / 160;
    float window[400];
    for (int i = 0; i < 400; ++i)
        window[i] = 0.5f - 0.5f * windowCos(static_cast<float>(i) * (std::numbers::pi_v<float> / 200));
    vector<float> data(frames * 400);
    for (int i = 0; i < frames; ++i) {
        for (int j = 0; j < 400; ++j) {
            int k = std::abs(160 * i + j - 200);
            if (k >= count) k = 2 * count - k - 2;
            data[400 * i + j] = window[j] * pcm[k];
        }
    }
    // CPU preserves float32 precision here. Metal accelerates all model layers.
    auto spectrum = mx::fft::rfft(array(data.begin(), {frames, 400}), -1, mx::fft::FFTNorm::Backward, mx::Device::cpu);
    auto mel = mx::matmul(mx::square(mx::abs(spectrum, mx::Device::cpu), mx::Device::cpu), bank, mx::Device::cpu);
    mx::eval(mel);
    vector<float> out(mel.size());
    for (size_t i = 0; i < out.size(); ++i) {
        const float value = mel.data<float>()[i];
        if (!std::isfinite(value)) throw std::invalid_argument("non-finite mel");
        out[i] = logSpectrum(std::max(1e-10f, value));
    }
    auto log = array(out.begin(), mel.shape());
    return (mx::maximum(log, mx::max(log) - 8.f) + 4.f) * 0.25f;
}

array gelu(const array& x) {
    return x * (1.f + mx::erf(x / std::sqrt(2.f))) * 0.5f;
}

array split_heads(const array& x, int heads) {
    return mx::transpose(mx::reshape(x, {1, x.shape(0), heads, -1}), {0,2,1,3});
}

array merge_heads(const array& x) {
    return mx::reshape(mx::transpose(x, {0,2,1,3}), {x.shape(2), -1});
}

struct Cache {
    std::optional<array> keys, values;
};

struct Qwen {
    const bool align;
    std::unordered_map<string, array> params;
    const array bank = filters();

    Qwen(const string& filename, bool is_align) : align(is_align) {
        // Check the fixed checkpoint format before submitting operations.
        if (std::filesystem::file_size(filename) != (align ? 1835539240ULL : 2463307541ULL))
            throw std::invalid_argument("invalid speech checkpoint size");
        params = mx::load_safetensors(filename).first;
        const auto& table = params.at("model.embed_tokens.weight");
        if (table.shape() != (align ? mx::Shape{152064, 1024} : mx::Shape{151936, 512}) ||
            table.dtype() != (align ? mx::bfloat16 : mx::uint32))
            throw std::invalid_argument("incompatible speech checkpoint");
        vector<array> weights;
        for (const auto& p : params) weights.push_back(p.second);
        weights.push_back(bank);
        mx::eval(weights);
    }

    // Count each allocated buffer once, including the filter bank. The
    // process-wide MLX cache and shared Metal driver are not model buffers.
    size_t buffer_bytes() const {
        std::unordered_set<const void*> seen;
        size_t bytes = 0;
        auto count = [&](const array& a) {
            if (!seen.insert(a.buffer().ptr()).second) return;
            const auto size = a.buffer_size();
            if (size > SIZE_MAX - bytes) throw std::overflow_error("speech model size");
            bytes += size;
        };
        count(bank);
        for (const auto& p : params) count(p.second);
        return bytes;
    }

    array linear(const array& x, const string& name) const {
        const auto& w = params.at(name + ".weight");
        if (w.dtype() == mx::uint32)
            return mx::quantized_matmul(x, w, params.at(name + ".scales"),
                                        params.at(name + ".biases"), true, 64, 8);
        auto bias = params.find(name + ".bias");
        if (bias != params.end()) return mx::addmm(bias->second, x, mx::transpose(w));
        return mx::matmul(x, mx::transpose(w));
    }

    array layer_norm(const array& x, const string& name) const {
        return mx::fast::layer_norm(x, params.at(name + ".weight"), params.at(name + ".bias"), 1e-5f);
    }

    array rms(const array& x, const string& name) const {
        return mx::fast::rms_norm(x, params.at(name + ".weight"), 1e-6f);
    }

    array embed(const Tokens& tokens) const {
        auto ids = array(tokens.begin(), {static_cast<int>(tokens.size())});
        auto rows = [&](const string& name) {
            return mx::take(params.at("model.embed_tokens." + name), ids, 0);
        };
        if (align) return rows("weight");
        return mx::dequantize(rows("weight"), rows("scales"), rows("biases"), 64, 8);
    }

    // Audio attention is block diagonal. Process one 8 s block at a time,
    // resetting the positional embeddings in each 100-frame convolution chunk.
    array encode_block(array x, int width) const {
        const int n = x.shape(0);
        const int chunks = (n + width - 1) / width;
        const int valid = (n / 100) * 13 + (n % 100 + 7) / 8;
        if (n != chunks * width)
            x = mx::pad(x, {0}, {0}, {chunks * width - n}, array(0.f));
        x = mx::transpose(mx::reshape(x, {chunks, width, 128, 1}), {0,2,1,3});
        for (int i = 1; i <= 3; ++i) {
            auto name = "audio_tower.conv2d" + std::to_string(i);
            x = gelu(mx::conv2d(x, params.at(name + ".weight"), {2,2}, {1,1}) + params.at(name + ".bias"));
        }
        const int steps = x.shape(2);
        x = mx::reshape(mx::transpose(x, {0,2,3,1}), {chunks, steps, 7680});
        auto freq = mx::exp(mx::arange(512, mx::float32) * (-std::log(10000.f) / 511));
        auto pos = mx::reshape(mx::arange(steps, mx::float32), {steps, 1}) * freq;
        x = linear(x, "audio_tower.conv_out") + mx::concatenate({mx::sin(pos), mx::cos(pos)}, 1);
        x = mx::slice(mx::reshape(x, {-1, 1024}), {0,0}, {valid,1024});
        for (int i = 0; i < 24; ++i) {
            auto layer = "audio_tower.layers." + std::to_string(i) + ".";
            auto attn = layer + "self_attn.";
            auto y = layer_norm(x, layer + "self_attn_layer_norm");
            auto q = split_heads(linear(y, attn + "q_proj"), 16);
            auto k = split_heads(linear(y, attn + "k_proj"), 16);
            auto v = split_heads(linear(y, attn + "v_proj"), 16);
            auto z = mx::fast::scaled_dot_product_attention(q, k, v, 0.125f);
            x = x + linear(merge_heads(z), attn + "out_proj");
            y = layer_norm(x, layer + "final_layer_norm");
            x = x + linear(gelu(linear(y, layer + "fc1")), layer + "fc2");
        }
        x = layer_norm(x, "audio_tower.ln_post");
        x = gelu(linear(x, "audio_tower.proj1"));
        return linear(x, "audio_tower.proj2");
    }

    array encode(const float* pcm, int count) const {
        auto features = spectrogram(pcm, count, bank);
        const int n = features.shape(0);
        vector<array> blocks;
        for (int start = 0; start < n; start += 800) {
            auto block = mx::slice(features, {start,0}, {std::min(start + 800,n),128});
            blocks.push_back(encode_block(block, std::min(n, 100)));
            mx::eval(blocks.back());
        }
        return mx::astype(mx::concatenate(blocks, 0), mx::bfloat16);
    }

    array decode(array x, Cache* cache = nullptr, int offset = 0) const {
        for (int i = 0; i < 28; ++i) {
            auto layer = "model.layers." + std::to_string(i) + ".";
            auto attn = layer + "self_attn.";
            auto y = rms(x, layer + "input_layernorm");
            auto project = [&](const string& key, int heads) {
                auto h = split_heads(linear(y, attn + key + "_proj"), heads);
                return mx::fast::rope(rms(h, attn + key + "_norm"), 128, false, 1000000.f, 1.f, offset);
            };
            auto q = project("q", 16);
            auto k = project("k", 8);
            auto v = split_heads(linear(y, attn + "v_proj"), 8);
            if (cache) {
                auto& c = cache[i];
                if (c.keys) {
                    k = mx::concatenate({*c.keys,k}, 2);
                    v = mx::concatenate({*c.values,v}, 2);
                }
                c.keys = k;
                c.values = v;
            }
            auto z = mx::fast::scaled_dot_product_attention(q, k, v, 1.f / std::sqrt(128.f),
                                                            -1, x.shape(0) == 1 ? "" : "causal");
            x = x + linear(merge_heads(z), attn + "o_proj");
            y = rms(x, layer + "post_attention_layernorm");
            auto gate = linear(y, layer + "mlp.gate_proj");
            auto up = linear(y, layer + "mlp.up_proj");
            x = x + linear((gate * mx::sigmoid(gate)) * up, layer + "mlp.down_proj");
        }
        return rms(x, "model.norm");
    }

    int transcribe(const float* pcm, int count, uint32_t language, uint32_t* output, int capacity) const {
        // <|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|>...
        Tokens prefix{151644, 8948, 198, 151645, 198, 151644, 872, 198, 151669};
        Tokens suffix{151670, 151645, 198, 151644, 77091, 198};
        if (language) suffix.insert(suffix.end(), {11528, language, 151704});
        auto x = mx::concatenate({embed(prefix), encode(pcm, count), embed(suffix)}, 0);
        Cache cache[28];
        int offset = 0;
        for (int i = 0; i < capacity; ++i) {
            auto y = decode(x, cache, offset);
            offset += x.shape(0);
            auto last = mx::slice(y, {y.shape(0)-1, 0}, y.shape());
            auto token = mx::argmax(linear(last, "model.embed_tokens")).item<uint32_t>();
            if (token == 151643 || token == 151645) return i;
            output[i] = token;
            x = embed({token});
        }
        return -2; // never pass a truncated reference on as a complete transcript
    }

    void timestamps(const float* pcm, int count, const uint32_t* ids, int size, uint32_t* output, int n) const {
        auto audio = encode(pcm, count);
        Tokens suffix{151670};
        Tokens positions;
        for (int i = 0; i < size; ++i) {
            if (ids[i] >= 152064) throw std::invalid_argument("bad token");
            if (ids[i] == 151705) positions.push_back(audio.shape(0) + 2 + i);
            suffix.push_back(ids[i]);
        }
        if (positions.size() != static_cast<size_t>(n)) throw std::invalid_argument("invalid timestamp count");
        auto x = mx::concatenate({embed({151669}), audio, embed(suffix)}, 0);
        auto y = mx::take(decode(x), array(positions.begin(), {n}), 0);
        auto result = mx::argmax(linear(y, "lm_head"), -1);
        mx::eval(result);
        std::copy_n(result.data<uint32_t>(), n, output);
    }
};

// Keep the two model types serialized. A caller may use the engine in
// successive jobs on different threads. No exceptions cross the C ABI.
std::mutex execution;
}

extern "C" __attribute__((visibility("default"))) uint32_t ct_qwen_abi() noexcept { return 2; }

extern "C" __attribute__((visibility("default"))) void* ct_qwen_open(const char* filename, bool align, size_t* bytes) noexcept {
    try {
        std::lock_guard lock(execution);
        // The MLX cache limit is shared with other clients of the library.
        // A model session owns its tensors, not the library-wide setting.
        auto model = std::make_unique<Qwen>(filename, align);
        *bytes = model->buffer_bytes();
        return model.release();
    } catch (...) {
        return nullptr;
    }
}

extern "C" __attribute__((visibility("default"))) void ct_qwen_close(void* handle) noexcept {
    try {
        std::lock_guard lock(execution);
        delete static_cast<Qwen*>(handle);
        mx::clear_cache();
    } catch (...) {}
}

extern "C" __attribute__((visibility("default"))) int ct_qwen_asr(void* handle, const float* pcm, int count, uint32_t language,
                           uint32_t* output, int capacity) noexcept {
    try {
        std::lock_guard lock(execution);
        auto& q = *static_cast<Qwen*>(handle);
        if (q.align || count < 400 || count > 16000 * 120 || capacity < 1 || capacity > 512 ||
            language >= 151936) return -1;
        return q.transcribe(pcm, count, language, output, capacity);
    } catch (...) {
        return -1;
    }
}

extern "C" __attribute__((visibility("default"))) int ct_qwen_align(void* handle, const float* pcm, int count, const uint32_t* ids,
                             int size, uint32_t* output, int n) noexcept {
    try {
        std::lock_guard lock(execution);
        auto& q = *static_cast<Qwen*>(handle);
        if (!q.align || count < 400 || count > 16000 * 121 || n <= 0 || size < n || size > 8192)
            return -1;
        q.timestamps(pcm, count, ids, size, output, n);
        return 0;
    } catch (...) {
        return -1;
    }
}
