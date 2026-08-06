import torch
import torch.nn as nn
import torch.nn.functional as F
import torch.nn.init as init


class L2Norm(nn.Module):
    """
    L2 normalization layer
    """
    def __init__(self, n_channels, scale=20):
        super(L2Norm, self).__init__()
        self.n_channels = n_channels
        self.gamma = scale
        self.eps = 1e-10
        self.weight = nn.Parameter(torch.Tensor(self.n_channels))
        self.reset_parameters()

    def reset_parameters(self):
        init.constant_(self.weight, self.gamma)

    def forward(self, x):
        norm = x.pow(2).sum(dim=1, keepdim=True).sqrt() + self.eps
        x = torch.div(x, norm)
        out = self.weight.unsqueeze(0).unsqueeze(2).unsqueeze(3).expand_as(x) * x
        return out


class ConvBNReLU(nn.Sequential):
    def __init__(self, in_planes, out_planes, kernel_size=3, stride=1, groups=1):
        padding = (kernel_size - 1) // 2
        super(ConvBNReLU, self).__init__(
            nn.Conv2d(in_planes, out_planes, kernel_size, stride, padding, groups=groups, bias=False),
            nn.BatchNorm2d(out_planes),
            nn.ReLU6(inplace=True)
        )
        self.out_channels = out_planes


class InvertedResidual(nn.Module):
    """
    Inverted Residual block for MobileNetV2
    """
    def __init__(self, inp, oup, stride, expand_ratio):
        super(InvertedResidual, self).__init__()
        self.stride = stride
        assert stride in [1, 2]

        hidden_dim = int(round(inp * expand_ratio))
        self.use_res_connect = self.stride == 1 and inp == oup

        layers = []
        if expand_ratio != 1:
            layers.append(ConvBNReLU(inp, hidden_dim, kernel_size=1))
        layers.extend([
            ConvBNReLU(hidden_dim, hidden_dim, stride=stride, groups=hidden_dim),
            nn.Conv2d(hidden_dim, oup, 1, 1, 0, bias=False),
            nn.BatchNorm2d(oup),
        ])
        self.conv = nn.Sequential(*layers)
        self.out_channels = oup

    def forward(self, x):
        if self.use_res_connect:
            return x + self.conv(x)
        else:
            return self.conv(x)


def _make_divisible(v, divisor, min_value=None):
    if min_value is None:
        min_value = divisor
    new_v = max(min_value, int(v + divisor / 2) // divisor * divisor)
    if new_v < 0.9 * v:
        new_v += divisor
    return new_v


def mobilenet_v2_backbone():
    """
    Create MobileNetV2 backbone
    """
    width_mult = 1.0
    round_nearest = 8
    inverted_residual_setting = [
        # t, c, n, s
        [1, 16, 1, 1],
        [6, 24, 2, 2],
        [6, 32, 3, 2],
        [6, 64, 4, 2],
        [6, 96, 3, 1],
        [6, 160, 3, 2],
        [6, 320, 1, 1],
    ]

    input_channel = _make_divisible(32 * width_mult, round_nearest)
    last_channel = _make_divisible(1280 * max(1.0, width_mult), round_nearest)
    
    features = [ConvBNReLU(3, input_channel, stride=2)]
    
    for t, c, n, s in inverted_residual_setting:
        output_channel = _make_divisible(c * width_mult, round_nearest)
        for i in range(n):
            stride = s if i == 0 else 1
            features.append(InvertedResidual(input_channel, output_channel, stride, expand_ratio=t))
            input_channel = output_channel
    
    features.append(ConvBNReLU(input_channel, last_channel, kernel_size=1))
    
    return nn.Sequential(*features)


def add_extras_mobilenetv2(in_channels):
    """
    Extra layers for MobileNetV2 SSD
    """
    layers = []
    layers += [InvertedResidual(in_channels, 512, stride=2, expand_ratio=0.2)]
    layers += [InvertedResidual(512, 256, stride=2, expand_ratio=0.25)]
    layers += [InvertedResidual(256, 256, stride=2, expand_ratio=0.5)]
    layers += [InvertedResidual(256, 64, stride=2, expand_ratio=0.25)]
    return nn.ModuleList(layers)


class SSD_MobileNetV2(nn.Module):
    """
    SSD with MobileNetV2 backbone
    Architecture from ssd-pytorch project
    """
    def __init__(self, num_classes=2):
        super(SSD_MobileNetV2, self).__init__()
        self.num_classes = num_classes
        
        # MobileNetV2 backbone
        self.mobilenet = mobilenet_v2_backbone()
        
        # Extra layers
        self.extras = add_extras_mobilenetv2(1280)
        
        # L2 normalization for first feature map
        self.L2Norm = L2Norm(96, scale=20)
        
        # Number of boxes per feature map location
        # [19x19, 10x10, 5x5, 3x3, 2x2, 1x1]
        mbox = [6, 6, 6, 6, 6, 6]
        
        # Localization and classification layers
        loc_layers = []
        conf_layers = []
        
        # From backbone: layer 13 (96 channels) and last layer (1280 channels)
        backbone_source = [13, -1]
        for k, v in enumerate(backbone_source):
            loc_layers += [nn.Conv2d(self.mobilenet[v].out_channels, mbox[k] * 4, kernel_size=3, padding=1)]
            conf_layers += [nn.Conv2d(self.mobilenet[v].out_channels, mbox[k] * num_classes, kernel_size=3, padding=1)]
        
        # From extra layers
        for k, v in enumerate(self.extras, 2):
            loc_layers += [nn.Conv2d(v.out_channels, mbox[k] * 4, kernel_size=3, padding=1)]
            conf_layers += [nn.Conv2d(v.out_channels, mbox[k] * num_classes, kernel_size=3, padding=1)]
        
        self.loc = nn.ModuleList(loc_layers)
        self.conf = nn.ModuleList(conf_layers)
    
    def forward(self, x):
        """
        Forward pass
        Args:
            x: input tensor (batch_size, 3, 300, 300)
        Returns:
            loc: (batch_size, num_priors, 4)
            conf: (batch_size, num_priors, num_classes)
        """
        sources = []
        loc = []
        conf = []
        
        # Get feature from layer 13 (96 channels, 19x19)
        for k in range(14):
            x = self.mobilenet[k](x)
        
        # L2 normalize and add to sources
        s = self.L2Norm(x)
        sources.append(s)
        
        # Continue backbone to get last feature (1280 channels, 10x10)
        for k in range(14, len(self.mobilenet)):
            x = self.mobilenet[k](x)
        sources.append(x)
        
        # Extra layers (512, 256, 256, 64 channels)
        for v in self.extras:
            x = F.relu(v(x), inplace=True)
            sources.append(x)
        
        # Apply detection heads
        for (x, l, c) in zip(sources, self.loc, self.conf):
            loc.append(l(x).permute(0, 2, 3, 1).contiguous())
            conf.append(c(x).permute(0, 2, 3, 1).contiguous())
        
        # Concatenate predictions
        loc = torch.cat([o.view(o.size(0), -1) for o in loc], 1)
        conf = torch.cat([o.view(o.size(0), -1) for o in conf], 1)
        
        # Reshape
        loc = loc.view(loc.size(0), -1, 4)
        conf = conf.view(conf.size(0), -1, self.num_classes)
        
        return loc, conf


def create_model(num_classes=2):
    """
    Create SSD MobileNetV2 model
    """
    return SSD_MobileNetV2(num_classes=num_classes)


if __name__ == "__main__":
    # Test model
    model = create_model(num_classes=2)
    x = torch.randn(1, 3, 300, 300)
    loc, conf = model(x)
    print(f"Input shape: {x.shape}")
    print(f"Location predictions shape: {loc.shape}")
    print(f"Confidence predictions shape: {conf.shape}")
    print(f"Number of priors: {loc.shape[1]}")
