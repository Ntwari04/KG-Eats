import 'package:flutter/material.dart';

import 'theme.dart';

/// The app's logo tile (a different symbol for customers and couriers) with the name beside it.
class BrandMark extends StatelessWidget {
  const BrandMark({super.key, this.label = 'Kigali Eats'});

  final String label;

  @override
  Widget build(BuildContext context) {
    return Row(
      children: [
        // each app ships its own logo as assets/brand.png
        Image.asset('assets/brand.png', width: 40, height: 40, excludeFromSemantics: true,
            errorBuilder: (_, _, _) => const Icon(Icons.restaurant, color: KeColors.indigo, size: 40)),
        const SizedBox(width: KeSpace.md),
        Flexible(
          child: Text(label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700)),
        ),
      ],
    );
  }
}
